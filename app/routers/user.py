# SPDX-FileCopyrightText: 2026 Inria
# SPDX-License-Identifier: AGPL-3.0-or-later

"""User router — self-service operations (path prefix /user)."""

import logging

from fastapi import APIRouter, Body, Depends, HTTPException, status
from starlette.exceptions import HTTPException as StarletteHTTPException

from app.clients.ldap_client import LdapClient
from app.core.deps import (
    get_destinations_service,
    get_ldap_client,
    get_users_service,
)
from app.core.errors import error_detail
from app.core.security import require_scopes
from app.schemas.streaming import StreamingDestination, StreamingDestinationInfo
from app.schemas.user import NewPassword, StreamingUser, User
from app.services.destinations_service import (
    DestinationsService,
    StreamingProxyError,
)
from app.services.users_service import UsersService

router = APIRouter(prefix="/user", tags=["user"])
logger = logging.getLogger(__name__)


def _err(exc: Exception) -> HTTPException:
    if isinstance(exc, StarletteHTTPException):
        return exc
    if isinstance(exc, PermissionError):
        return HTTPException(status.HTTP_403_FORBIDDEN, detail=error_detail(exc))
    if isinstance(exc, (ValueError, IndexError)):
        return HTTPException(status.HTTP_400_BAD_REQUEST, detail=error_detail(exc))
    if isinstance(exc, FileNotFoundError):
        return HTTPException(status.HTTP_404_NOT_FOUND, detail=error_detail(exc))
    return HTTPException(
        status.HTTP_500_INTERNAL_SERVER_ERROR, detail=error_detail(exc)
    )


@router.get("/keys")
async def get_ssh_keys(
    current_user: User = Depends(require_scopes("read")),
    service: UsersService = Depends(get_users_service),
):
    try:
        user = service.get_ssh_keys(current_user.login or "")
        return user.model_dump(exclude_none=True)
    except Exception as exc:
        raise _err(exc)


@router.post("/keys")
async def set_ssh_keys(
    body: dict = Body(...),
    current_user: User = Depends(require_scopes("ssh-keys:add", "account")),
    service: UsersService = Depends(get_users_service),
):
    try:
        user = User(login=current_user.login, sshkeys=body.get("sshkeys", []))
        if current_user.scopes is not None and "account" not in current_user.scopes:
            # ssh-keys:add only: adding, never removing nor replacing a key
            current = service.get_ssh_keys(current_user.login or "").sshkeys or []
            if not set(current) <= set(user.sshkeys or []):
                raise HTTPException(
                    status.HTTP_403_FORBIDDEN,
                    detail="Removing SSH keys needs the account scope",
                )
        service.set_ssh_keys(user)
    except Exception as exc:
        raise _err(exc)


@router.delete("/keys/{key_id}")
async def delete_ssh_key(
    key_id: int,
    current_user: User = Depends(require_scopes("account")),
    service: UsersService = Depends(get_users_service),
):
    try:
        service.delete_ssh_key(current_user.login or "", key_id)
    except Exception as exc:
        raise _err(exc)


@router.get("")
async def get_user(
    current_user: User = Depends(require_scopes("read")),
    service: UsersService = Depends(get_users_service),
):
    try:
        user = service.get_user(current_user.login or "")
        return user.model_dump(exclude_none=True)
    except Exception as exc:
        raise _err(exc)


@router.get("/streaming", response_model=StreamingUser)
async def get_user_streaming(
    current_user: User = Depends(require_scopes("read", "streaming")),
    ldap_client: LdapClient = Depends(get_ldap_client),
):
    """Login and tenant (uidNumber) of the user, for the reads of the
    streamed measures (streaming proxy, with the user credentials)"""
    try:
        login = current_user.login or ""
        return StreamingUser(login=login, account_id=ldap_client.get_uid_number(login))
    except Exception as exc:
        raise _err(exc)


@router.get("/streaming/destinations", response_model=list[StreamingDestinationInfo])
async def get_streaming_destinations(
    current_user: User = Depends(require_scopes("destinations")),
    service: DestinationsService = Depends(get_destinations_service),
):
    """Destinations of the streamed measures of the user, without the
    secrets"""
    try:
        return service.get_destinations(current_user.login or "")
    except Exception as exc:
        raise _err(exc)


@router.post("/streaming/destinations")
async def save_streaming_destination(
    destination: StreamingDestination,
    current_user: User = Depends(require_scopes("destinations")),
    service: DestinationsService = Depends(get_destinations_service),
):
    try:
        service.save_destination(destination, current_user.login or "")
    except Exception as exc:
        raise _err(exc)


@router.put("/streaming/destinations/{name}")
async def modify_streaming_destination(
    name: str,
    destination: StreamingDestination,
    current_user: User = Depends(require_scopes("destinations")),
    service: DestinationsService = Depends(get_destinations_service),
):
    """Replace a destination; without a secret, the stored one is kept"""
    try:
        service.modify_destination(destination, current_user.login or "", name)
    except Exception as exc:
        raise _err(exc)


@router.delete("/streaming/destinations/{name}")
async def delete_streaming_destination(
    name: str,
    current_user: User = Depends(require_scopes("destinations")),
    service: DestinationsService = Depends(get_destinations_service),
):
    """Refused while a profile streams to the destination"""
    try:
        service.delete_destination(name, current_user.login or "")
    except Exception as exc:
        raise _err(exc)


@router.post("/streaming/destinations/{name}/test")
async def test_streaming_destination(
    name: str,
    current_user: User = Depends(require_scopes("destinations")),
    service: DestinationsService = Depends(get_destinations_service),
):
    """Send one test point to a destination (streaming proxy):
    {"ok": bool, "error": str|null}; 503 without the streaming proxy"""
    try:
        return await service.test_destination(name, current_user.login or "")
    except StreamingProxyError as exc:
        code = (
            status.HTTP_503_SERVICE_UNAVAILABLE
            if exc.unavailable
            else status.HTTP_502_BAD_GATEWAY
        )
        raise HTTPException(code, detail=error_detail(exc))
    except Exception as exc:
        raise _err(exc)


@router.put("/password")
async def update_password(
    body: NewPassword,
    current_user: User = Depends(require_scopes("account")),
    service: UsersService = Depends(get_users_service),
):
    try:
        service.set_password(
            current_user.login or "",
            body.old_password,
            body.new_password,
            body.confirm_new_password,
        )
    except Exception as exc:
        raise _err(exc)


@router.put("")
async def modify_user(
    user: User,
    current_user: User = Depends(require_scopes("account")),
    service: UsersService = Depends(get_users_service),
):
    try:
        user.login = current_user.login
        await service.modify_user(user, by=current_user.login)
    except Exception as exc:
        raise _err(exc)


@router.delete("")
async def delete_user(
    current_user: User = Depends(require_scopes("account")),
    service: UsersService = Depends(get_users_service),
):
    try:
        await service.delete_user(current_user, admin=False, mailing_list=True)
    except Exception as exc:
        raise _err(exc)
