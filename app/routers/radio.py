# SPDX-FileCopyrightText: 2026 Inria
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Radio router: links between the nodes of a site, and the measures they
come from (paths /radio and /sites/{site}/radio)."""

import csv
import io
import logging
import shutil
from pathlib import Path
from typing import Annotated, Any, Literal

from fastapi import (
    APIRouter,
    BackgroundTasks,
    Depends,
    HTTPException,
    Query,
    Request,
    status,
)
from fastapi import Path as PathParam
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import FileResponse, PlainTextResponse
from starlette.background import BackgroundTask

from app.core.config import Settings, get_settings
from app.core.deps import get_radio_service
from app.core.errors import error_detail
from app.core.security import get_admin_user, get_radio_uploader
from app.schemas.radio import (
    MEASURE_ID_PATTERN,
    NODE_PATTERN,
    SITE_PATTERN,
    Links,
    MeasureDetails,
    MeasureInfo,
    MeasureList,
    MeasureState,
    MeasureStateUpdate,
    NeighborsList,
    Radio,
    RadioSummaryList,
)
from app.schemas.user import User
from app.services.radio_files import MEASURE_FILES, MeasureContent, RadioFormatError
from app.services.radio_service import RadioService
from app.utils.mail import send_email

router = APIRouter(tags=["radio"])
logger = logging.getLogger(__name__)

Site = Annotated[str, PathParam(pattern=SITE_PATTERN)]
MeasureId = Annotated[str, PathParam(pattern=MEASURE_ID_PATTERN)]

# Nodes of a request for the links inside a set, at most
_NODES_MAX = 300

_CSV_COLUMNS = [
    "tx",
    "rx",
    "sent",
    "received",
    "prr",
    "rssi",
    "rssi_std",
    "rssi_min",
    "rssi_max",
    "lqi",
    "measure",
]


def _err(exc: Exception) -> HTTPException:
    if isinstance(exc, HTTPException):
        return exc
    if isinstance(exc, FileNotFoundError):
        return HTTPException(status.HTTP_404_NOT_FOUND, detail=error_detail(exc))
    if isinstance(exc, FileExistsError):
        return HTTPException(status.HTTP_409_CONFLICT, detail=error_detail(exc))
    if isinstance(exc, ValueError):
        return HTTPException(status.HTTP_400_BAD_REQUEST, detail=error_detail(exc))
    return HTTPException(
        status.HTTP_500_INTERNAL_SERVER_ERROR, detail=error_detail(exc)
    )


def _node_names(nodes: str | None) -> list[str] | None:
    """Names of a comma separated list of nodes."""
    if nodes is None:
        return None
    names = sorted(set(nodes.split(",")))
    if len(names) > _NODES_MAX or not all(NODE_PATTERN.match(name) for name in names):
        raise ValueError(f"Invalid nodes, at most {_NODES_MAX} names like m3-12")
    return names


@router.get("/radio", response_model=RadioSummaryList)
async def get_radio(service: RadioService = Depends(get_radio_service)):
    """Sites and radios with a published measure."""
    try:
        return {"items": await run_in_threadpool(service.summaries)}
    except Exception as exc:
        raise _err(exc)


@router.get("/sites/{site}/radio", response_model=RadioSummaryList)
async def get_site_radio(
    site: Site, service: RadioService = Depends(get_radio_service)
):
    """Radios measured on a site: channels, powers, date of the links."""
    try:
        return {"items": await run_in_threadpool(service.summaries, site)}
    except Exception as exc:
        raise _err(exc)


@router.get("/sites/{site}/radio/{radio}/links", response_model=Links)
async def get_links(
    site: Site,
    radio: Radio,
    channel: int | None = None,
    power: int | None = None,
    node: Annotated[str | None, Query(pattern=NODE_PATTERN.pattern)] = None,
    nodes: str | None = None,
    min_prr: Annotated[float | None, Query(ge=0, le=1)] = None,
    min_rssi: float | None = None,
    format: Literal["json", "csv"] = "json",
    service: RadioService = Depends(get_radio_service),
):
    """Links of a configuration, the default one when it is omitted: those
    from and to ``node``, those inside ``nodes``, or all of them."""
    try:
        if node is not None and nodes is not None:
            raise ValueError("node and nodes cannot be given together")
        links = await run_in_threadpool(
            service.links,
            site,
            radio,
            channel,
            power,
            node,
            _node_names(nodes),
            min_prr,
            min_rssi,
        )
    except Exception as exc:
        raise _err(exc)
    if format == "csv":
        return PlainTextResponse(_links_csv(links["items"]), media_type="text/csv")
    return links


def _links_csv(items: list[dict[str, Any]]) -> str:
    output = io.StringIO()
    writer = csv.DictWriter(output, _CSV_COLUMNS, lineterminator="\n")
    writer.writeheader()
    writer.writerows(items)
    return output.getvalue()


@router.get("/sites/{site}/radio/{radio}/neighbors", response_model=NeighborsList)
async def get_neighbors(
    site: Site,
    radio: Radio,
    channel: int | None = None,
    power: int | None = None,
    min_prr: Annotated[float, Query(ge=0, le=1)] = 0.0,
    service: RadioService = Depends(get_radio_service),
):
    """Per node, how many nodes it hears and is heard by in a configuration."""
    try:
        return await run_in_threadpool(
            service.neighbors, site, radio, channel, power, min_prr
        )
    except Exception as exc:
        raise _err(exc)


@router.get("/sites/{site}/radio/{radio}/measures", response_model=MeasureList)
async def get_measures(
    site: Site, radio: Radio, service: RadioService = Depends(get_radio_service)
):
    """The measures kept, latest first."""
    try:
        return {"items": await run_in_threadpool(service.measures, site, radio)}
    except Exception as exc:
        raise _err(exc)


@router.get("/sites/{site}/radio/{radio}/measures/{id}", response_model=MeasureDetails)
async def get_measure(
    site: Site,
    radio: Radio,
    id: MeasureId,
    service: RadioService = Depends(get_radio_service),
):
    try:
        return await run_in_threadpool(service.measure, site, radio, id)
    except Exception as exc:
        raise _err(exc)


@router.get("/sites/{site}/radio/{radio}/measures/{id}/download")
async def download_measure(
    site: Site,
    radio: Radio,
    id: MeasureId,
    service: RadioService = Depends(get_radio_service),
):
    """The files of a measure, in a tar archive."""
    try:
        archive, name = await run_in_threadpool(service.archive, site, radio, id)
    except Exception as exc:
        raise _err(exc)
    return FileResponse(
        str(archive),
        media_type="application/x-tar",
        filename=name,
        background=BackgroundTask(archive.unlink),
    )


def _save_files(form: Any, upload: Path) -> None:
    for name in MEASURE_FILES:
        with open(upload / name, "wb") as destination:
            shutil.copyfileobj(form[name].file, destination)


async def _after_upload(
    service: RadioService,
    settings: Settings,
    site: str,
    radio: str,
    measure: dict[str, Any],
    content: MeasureContent,
) -> None:
    """Builds the view with a published measure, and tells the admins."""
    try:
        if measure["state"] == MeasureState.published:
            await run_in_threadpool(service.rebuild, site, radio)
        subject, body = service.report(site, radio, measure, content)
        await send_email(
            settings.smtp_host,
            settings.smtp_port,
            settings.smtp_admin_email,
            subject,
            body,
            settings.smtp_admin_email,
        )
    except Exception:  # noqa: BLE001 - after the answer: nothing to answer to
        logger.exception("Radio measure %s of %s on %s", measure["id"], radio, site)


@router.post("/sites/{site}/radio/{radio}/measures")
async def upload_measure(
    site: Site,
    radio: Radio,
    request: Request,
    background: BackgroundTasks,
    user: User = Depends(get_radio_uploader),
    service: RadioService = Depends(get_radio_service),
    settings: Settings = Depends(get_settings),
):
    """Uploads a measure: its four files, in a multipart body. It is
    published at once when it passes the checks, kept as a draft otherwise.

    Answers 200 as the other uploads of the API: iotlabcli takes any other
    status for an error.
    """
    try:
        form = await request.form()
        missing = [
            name for name in MEASURE_FILES if not hasattr(form.get(name), "file")
        ]
        if missing:
            raise ValueError(f"Missing files: {', '.join(missing)}")
        known = await service.known_nodes(site)
        if not known:
            raise FileNotFoundError(f"Unknown site {site}")
        upload = await run_in_threadpool(service.new_upload, site, radio)
        try:
            await run_in_threadpool(_save_files, form, upload)
        except OSError:
            shutil.rmtree(upload, ignore_errors=True)
            raise
        measure, content = await run_in_threadpool(
            service.store, site, radio, upload, user.login or "", known
        )
    except RadioFormatError as exc:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, detail=error_detail(exc))
    except Exception as exc:
        raise _err(exc)
    background.add_task(_after_upload, service, settings, site, radio, measure, content)
    return measure


@router.put("/sites/{site}/radio/{radio}/measures/{id}", response_model=MeasureInfo)
async def update_measure(
    site: Site,
    radio: Radio,
    id: MeasureId,
    update: MeasureStateUpdate,
    background: BackgroundTasks,
    admin: User = Depends(get_admin_user),
    service: RadioService = Depends(get_radio_service),
):
    """Publishes or rejects a measure; the links are computed again."""
    try:
        measure = await run_in_threadpool(
            service.set_state, site, radio, id, update.state, admin.login or ""
        )
    except Exception as exc:
        raise _err(exc)
    background.add_task(run_in_threadpool, service.rebuild, site, radio)
    return measure


@router.delete(
    "/sites/{site}/radio/{radio}/measures/{id}",
    status_code=status.HTTP_204_NO_CONTENT,
)
async def delete_measure(
    site: Site,
    radio: Radio,
    id: MeasureId,
    background: BackgroundTasks,
    admin: User = Depends(get_admin_user),
    service: RadioService = Depends(get_radio_service),
):
    """Removes a measure; the links are computed again."""
    try:
        await run_in_threadpool(service.delete, site, radio, id)
    except Exception as exc:
        raise _err(exc)
    background.add_task(run_in_threadpool, service.rebuild, site, radio)
