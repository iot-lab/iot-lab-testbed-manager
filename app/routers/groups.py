# SPDX-FileCopyrightText: 2026 Inria
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Groups router — group CRUD (path prefix /groups)."""

import logging

from fastapi import APIRouter, Depends, HTTPException, status
from starlette.exceptions import HTTPException as StarletteHTTPException

from app.core.deps import get_users_service
from app.core.errors import error_detail
from app.core.security import get_admin_user
from app.schemas.user import Group, User
from app.services.users_service import UsersService

router = APIRouter(prefix="/groups", tags=["groups"])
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


@router.get("")
async def get_groups(
    admin_user: User = Depends(get_admin_user),
    service: UsersService = Depends(get_users_service),
):
    try:
        groups = service.get_groups()
        # Bare array, as the Java service returned and the webportal expects
        return [g.model_dump() for g in groups]
    except Exception as exc:
        raise _err(exc)


@router.post("")
async def create_group(
    group: Group,
    admin_user: User = Depends(get_admin_user),
    service: UsersService = Depends(get_users_service),
):
    try:
        created = service.create_group(group)
        return created.model_dump()
    except Exception as exc:
        raise _err(exc)


@router.delete("/{name}")
async def delete_group(
    name: str,
    admin_user: User = Depends(get_admin_user),
    service: UsersService = Depends(get_users_service),
):
    try:
        service.delete_group(Group(name=name))
    except Exception as exc:
        raise _err(exc)
