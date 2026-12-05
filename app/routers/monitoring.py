# SPDX-FileCopyrightText: 2026 Inria
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Monitoring router — profile CRUD (path prefix /monitoring)."""

import logging

from fastapi import APIRouter, Body, Depends, HTTPException, status
from starlette.exceptions import HTTPException as StarletteHTTPException

from app.core.deps import get_profiles_service
from app.core.errors import error_detail
from app.core.security import require_scopes
from app.schemas.profile import Profile
from app.schemas.user import User
from app.services.profiles_service import ProfilesService

router = APIRouter(prefix="/monitoring", tags=["monitoring"])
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


@router.get("/{name}")
async def get_profile(
    name: str,
    current_user: User = Depends(require_scopes("profiles")),
    service: ProfilesService = Depends(get_profiles_service),
):
    try:
        profile = service.get_profile(name, current_user.login or "")
        return profile.model_dump(exclude_none=True)
    except Exception as exc:
        raise _err(exc)


@router.get("")
async def get_profiles(
    archi: str = "all",
    current_user: User = Depends(require_scopes("profiles")),
    service: ProfilesService = Depends(get_profiles_service),
):
    try:
        profiles = service.get_profiles(current_user.login or "", archi)
        # Bare array, as the Java service returned and the webportal expects
        return [p.model_dump(exclude_none=True) for p in profiles]
    except Exception as exc:
        raise _err(exc)


@router.post("")
async def save_profile(
    profile: Profile = Body(...),
    current_user: User = Depends(require_scopes("profiles")),
    service: ProfilesService = Depends(get_profiles_service),
):
    try:
        saved = service.save_profile(profile, current_user.login or "")
        return saved.model_dump(exclude_none=True)
    except Exception as exc:
        raise _err(exc)


@router.put("/{name}")
async def modify_profile(
    name: str,
    profile: Profile = Body(...),
    current_user: User = Depends(require_scopes("profiles")),
    service: ProfilesService = Depends(get_profiles_service),
):
    try:
        service.modify_profile(profile, current_user.login or "", name)
    except Exception as exc:
        raise _err(exc)


@router.delete("/{name}")
async def delete_profile(
    name: str,
    current_user: User = Depends(require_scopes("profiles")),
    service: ProfilesService = Depends(get_profiles_service),
):
    try:
        service.delete_profile(name, current_user.login or "")
    except Exception as exc:
        raise _err(exc)
