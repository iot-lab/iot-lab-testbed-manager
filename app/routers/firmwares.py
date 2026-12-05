# SPDX-FileCopyrightText: 2026 Inria
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Firmwares router — CRUD + format detection."""

import logging

from fastapi import APIRouter, Depends, HTTPException, Request, status
from fastapi.responses import FileResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

from app.core.deps import get_firmware_service
from app.core.errors import error_detail
from app.core.forms import read_form
from app.core.security import require_scopes
from app.schemas.common import ResourceType
from app.schemas.firmware import Firmware
from app.schemas.user import User
from app.services.firmware_service import FirmwareService

router = APIRouter(prefix="/firmwares", tags=["firmwares"])
logger = logging.getLogger(__name__)


def _err(exc: Exception) -> HTTPException:
    if isinstance(exc, StarletteHTTPException):
        return exc
    if isinstance(exc, ValueError):
        return HTTPException(status.HTTP_400_BAD_REQUEST, detail=error_detail(exc))
    if isinstance(exc, FileNotFoundError):
        return HTTPException(status.HTTP_404_NOT_FOUND, detail=error_detail(exc))
    return HTTPException(
        status.HTTP_500_INTERNAL_SERVER_ERROR, detail=error_detail(exc)
    )


async def _parse_firmware_multipart(request: Request) -> tuple[Firmware, bytes | None]:
    """Extract (firmware_meta, raw_content) from a multipart firmware upload."""
    form = await read_form(request)
    firmware: Firmware | None = None
    content: bytes | None = None
    for name, field in form.items():
        if hasattr(field, "read"):
            raw = await field.read()
            if name.endswith(".json"):
                firmware = Firmware.model_validate_json(raw)
            else:
                content = raw
        else:
            raw = str(field).encode()
            if name.endswith(".json"):
                firmware = Firmware.model_validate_json(raw)
    return firmware, content


@router.post("/checker")
async def check_firmware_format(
    request: Request,
    current_user: User = Depends(require_scopes("firmwares")),
    service: FirmwareService = Depends(get_firmware_service),
):
    try:
        # The webportal sends the FileReader data URL as a plain form field,
        # the CLI sends a file part: accept both.
        form = await read_form(request)
        content: bytes | None = None
        for name, field in form.items():
            if hasattr(field, "read"):
                content = await field.read()
            else:
                content = str(field).encode()
            break
        if content is None:
            raise HTTPException(
                status.HTTP_400_BAD_REQUEST, detail="Missing firmware file"
            )
        fmt = service.detect_format(content)
        return {"format": fmt}
    except HTTPException:
        raise
    except Exception as exc:
        raise _err(exc)


@router.get("/{name}/file")
async def get_firmware_file(
    name: str,
    current_user: User = Depends(require_scopes("firmwares")),
    service: FirmwareService = Depends(get_firmware_service),
):
    try:
        fw_path = service.get_firmware_file(current_user.login or "", name)
        return FileResponse(
            str(fw_path), media_type="application/octet-stream", filename=fw_path.name
        )
    except Exception as exc:
        raise _err(exc)


@router.get("/{name}")
async def get_firmware(
    name: str,
    current_user: User = Depends(require_scopes("firmwares")),
    service: FirmwareService = Depends(get_firmware_service),
):
    try:
        fw = service.get_firmware(current_user.login or "", name)
        return fw.model_dump(exclude_none=True)
    except Exception as exc:
        raise _err(exc)


@router.get("")
async def get_firmwares(
    type: ResourceType = ResourceType.all,
    archi: str | None = None,
    current_user: User = Depends(require_scopes("firmwares")),
    service: FirmwareService = Depends(get_firmware_service),
):
    try:
        fws = service.get_firmwares(current_user.login or "", type, archi)
        # Bare array, as the Java service returned and the webportal expects
        return [fw.model_dump(exclude_none=True) for fw in fws]
    except Exception as exc:
        raise _err(exc)


@router.post("")
async def save_firmware(
    request: Request,
    current_user: User = Depends(require_scopes("firmwares")),
    service: FirmwareService = Depends(get_firmware_service),
):
    try:
        firmware, content = await _parse_firmware_multipart(request)
        if firmware is None or content is None:
            raise HTTPException(
                status.HTTP_400_BAD_REQUEST,
                detail="Missing firmware metadata or file",
            )
        saved = service.save_user_firmware(current_user.login or "", firmware, content)
        return saved.model_dump(exclude_none=True)
    except HTTPException:
        raise
    except Exception as exc:
        raise _err(exc)


@router.put("/{name}")
async def modify_firmware(
    name: str,
    request: Request,
    current_user: User = Depends(require_scopes("firmwares")),
    service: FirmwareService = Depends(get_firmware_service),
):
    try:
        firmware, content = await _parse_firmware_multipart(request)
        if firmware is None:
            raise HTTPException(
                status.HTTP_400_BAD_REQUEST, detail="Missing firmware metadata"
            )
        service.modify_user_firmware(current_user.login or "", name, firmware, content)
    except HTTPException:
        raise
    except Exception as exc:
        raise _err(exc)


@router.delete("/{name}")
async def delete_firmware(
    name: str,
    current_user: User = Depends(require_scopes("firmwares")),
    service: FirmwareService = Depends(get_firmware_service),
):
    try:
        service.delete_user_firmware(current_user.login or "", name)
    except Exception as exc:
        raise _err(exc)
