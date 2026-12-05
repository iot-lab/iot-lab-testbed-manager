# SPDX-FileCopyrightText: 2026 Inria
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Nodes router — list resources and update properties."""

import logging

from fastapi import APIRouter, Depends, HTTPException, status
from starlette.exceptions import HTTPException as StarletteHTTPException

from app.core.deps import get_experiments_service, get_nodes_service
from app.core.errors import error_detail
from app.core.security import get_admin_user, require_scopes
from app.schemas.user import User
from app.services.experiments_service import ExperimentsService
from app.services.nodes_service import NodesService

router = APIRouter(prefix="/nodes", tags=["nodes"])
logger = logging.getLogger(__name__)


def _err(exc: Exception) -> HTTPException:
    if isinstance(exc, StarletteHTTPException):
        return exc
    if isinstance(exc, PermissionError):
        return HTTPException(status.HTTP_403_FORBIDDEN, detail=error_detail(exc))
    if isinstance(exc, ValueError):
        return HTTPException(status.HTTP_400_BAD_REQUEST, detail=error_detail(exc))
    if isinstance(exc, FileNotFoundError):
        return HTTPException(status.HTTP_404_NOT_FOUND, detail=error_detail(exc))
    return HTTPException(
        status.HTTP_500_INTERNAL_SERVER_ERROR, detail=error_detail(exc)
    )


@router.get("")
async def get_nodes(
    site: str = "all",
    archi: str = "all",
    state: str = "all",
    current_user: User = Depends(require_scopes("read")),
    service: ExperimentsService = Depends(get_experiments_service),
):
    try:
        resources = await service.get_nodes(
            current_user.login or "", site, archi, state
        )
        return {"items": [r.model_dump(exclude_none=True) for r in resources]}
    except Exception as exc:
        raise _err(exc)


@router.get("/ids")
async def get_nodes_ids(
    site: str = "all",
    archi: str = "all",
    state: str = "all",
    current_user: User = Depends(require_scopes("read")),
    service: ExperimentsService = Depends(get_experiments_service),
):
    try:
        result = await service.get_nodes_id(
            current_user.login or "", site, archi, state
        )
        return result.model_dump(exclude_none=True)
    except Exception as exc:
        raise _err(exc)


@router.put("")
async def update_nodes_properties(
    admin_user: User = Depends(get_admin_user),
    service: NodesService = Depends(get_nodes_service),
):
    try:
        await service.send_update_nodes_properties()
    except Exception as exc:
        raise _err(exc)
