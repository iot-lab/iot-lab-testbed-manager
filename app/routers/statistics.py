# SPDX-FileCopyrightText: 2026 Inria
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Statistics router — cached statistics files (path prefix /statistics)."""

import logging

from fastapi import APIRouter, Depends, HTTPException, status
from fastapi.responses import FileResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

from app.core.config import Settings, get_settings
from app.core.deps import (
    get_experiments_service,
    get_statistics_service,
    get_users_service,
)
from app.core.errors import error_detail
from app.core.scheduler import update_usage_summary_job
from app.core.security import get_admin_user
from app.schemas.user import User
from app.services.experiments_service import ExperimentsService
from app.services.statistics_service import StatisticsService
from app.services.usage_summary_service import SUMMARY_NAME
from app.services.users_service import UsersService

router = APIRouter(prefix="/statistics", tags=["statistics"])
logger = logging.getLogger(__name__)

_EXP_LIMIT = 1000


def _err(exc: Exception) -> HTTPException:
    if isinstance(exc, StarletteHTTPException):
        return exc
    if isinstance(exc, FileNotFoundError):
        return HTTPException(status.HTTP_404_NOT_FOUND, detail=error_detail(exc))
    if isinstance(exc, ValueError):
        return HTTPException(status.HTTP_400_BAD_REQUEST, detail=error_detail(exc))
    return HTTPException(
        status.HTTP_500_INTERNAL_SERVER_ERROR, detail=error_detail(exc)
    )


async def _do_update_statistics(
    stats: StatisticsService,
    users: UsersService,
    experiments: ExperimentsService,
) -> None:
    """Regenerate all statistics files from live data."""
    # Users snapshot
    user_list = users.get_users()
    stats.save_statistics(
        "users", [u.model_dump(mode="json", exclude_none=True) for u in user_list]
    )

    # Compute experiment page offsets from total terminated count
    total = await experiments.get_experiments_total()
    terminated = int(total.get("terminated", 0))
    offsets = list(range(0, max(terminated, 1), _EXP_LIMIT))
    stats.save_statistics("experiments-offset", offsets)

    # Save one file per offset page; skip existing pages except the last one
    last_offset = offsets[-1]
    for offset in offsets:
        stat_name = f"experiments-{offset}"
        if offset < last_offset and stats.statistics_file_exists(stat_name):
            continue
        jobs = await experiments.get_experiments(
            "Terminated,Error", str(_EXP_LIMIT), str(offset), include_nodes=True
        )
        stats.save_statistics(
            stat_name, [j.model_dump(mode="json", exclude_none=True) for j in jobs]
        )


@router.put("")
async def update_statistics(
    admin_user: User = Depends(get_admin_user),
    stats_service: StatisticsService = Depends(get_statistics_service),
    users_service: UsersService = Depends(get_users_service),
    experiments_service: ExperimentsService = Depends(get_experiments_service),
):
    try:
        await _do_update_statistics(stats_service, users_service, experiments_service)
    except Exception as exc:
        raise _err(exc)


@router.get("/experiments/offset")
async def get_experiments_offset(
    admin_user: User = Depends(get_admin_user),
    service: StatisticsService = Depends(get_statistics_service),
):
    try:
        data = service.get_statistics("experiments-offset")
        return {"offset": data}
    except FileNotFoundError:
        return {"offset": []}
    except Exception as exc:
        raise _err(exc)


@router.get("/users")
async def get_users_statistics(
    admin_user: User = Depends(get_admin_user),
    service: StatisticsService = Depends(get_statistics_service),
):
    try:
        return service.get_statistics("users")
    except Exception as exc:
        raise _err(exc)


@router.get("/experiments")
async def get_experiments_statistics(
    offset: int,
    admin_user: User = Depends(get_admin_user),
    service: StatisticsService = Depends(get_statistics_service),
):
    if offset < 0:
        raise HTTPException(
            status.HTTP_400_BAD_REQUEST, detail="Invalid offset parameter value"
        )
    try:
        return service.get_statistics(f"experiments-{offset}")
    except Exception as exc:
        raise _err(exc)


@router.get("/summary")
async def get_usage_summary(
    admin_user: User = Depends(get_admin_user),
    service: StatisticsService = Depends(get_statistics_service),
):
    """The usage summary of the statistics page (built once a week)."""
    try:
        path = service.statistics_path(SUMMARY_NAME)
    except Exception as exc:
        raise _err(exc)
    return FileResponse(path, media_type="application/json")


@router.put("/summary")
async def update_usage_summary(
    admin_user: User = Depends(get_admin_user),
    settings: Settings = Depends(get_settings),
):
    """Rebuild the usage summary now, from the statistics cache as it is."""
    try:
        await update_usage_summary_job(settings)
    except Exception as exc:
        raise _err(exc)
