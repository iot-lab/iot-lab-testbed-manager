"""Users router — admin user management (path prefix /users)."""

import logging
import re

from fastapi import APIRouter, Body, Depends, HTTPException, Query, status
from starlette.exceptions import HTTPException as StarletteHTTPException

from app.core.deps import get_users_service
from app.core.security import get_admin_user, is_optional_admin
from app.schemas.user import HASH_PATTERN, SendEmailRequest, User, UserState
from app.services.users_service import UsersService

router = APIRouter(prefix="/users", tags=["users"])
logger = logging.getLogger(__name__)


def _err(exc: Exception) -> HTTPException:
    if isinstance(exc, StarletteHTTPException):
        return exc
    if isinstance(exc, PermissionError):
        return HTTPException(status.HTTP_403_FORBIDDEN, detail=str(exc))
    if isinstance(exc, (ValueError, IndexError)):
        return HTTPException(status.HTTP_400_BAD_REQUEST, detail=str(exc))
    if isinstance(exc, FileNotFoundError):
        return HTTPException(status.HTTP_404_NOT_FOUND, detail=str(exc))
    return HTTPException(status.HTTP_500_INTERNAL_SERVER_ERROR, detail=str(exc))


@router.get("")
async def get_users(
    group: str | None = None,
    status: str | None = None,
    search: str | None = None,
    admin_user: User = Depends(get_admin_user),
    service: UsersService = Depends(get_users_service),
):
    try:
        users = service.get_users(status, group, search)
        # Bare array, as the Java service returned and the webportal expects
        return [u.model_dump(exclude_none=True) for u in users]
    except Exception as exc:
        raise _err(exc)


@router.post("/activate")
async def activate_user(
    body: dict = Body(...),
    service: UsersService = Depends(get_users_service),
):
    sha256 = body.get("hash") or body.get("sha256hash") or body.get("sha256")
    if not sha256:
        raise HTTPException(
            status.HTTP_400_BAD_REQUEST, detail="Missing activation hash"
        )
    if not re.match(HASH_PATTERN, sha256):
        raise HTTPException(
            status.HTTP_400_BAD_REQUEST, detail=f"Invalid hash value: {sha256}"
        )
    try:
        await service.activate_user(sha256)
    except FileNotFoundError as exc:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail=str(exc))
    except Exception as exc:
        raise _err(exc)


@router.post("/email")
async def send_users_email(
    request: SendEmailRequest,
    admin_user: User = Depends(get_admin_user),
    service: UsersService = Depends(get_users_service),
):
    try:
        await service.send_users_email(
            request.recipients, request.subject, request.body
        )
    except Exception as exc:
        raise _err(exc)


@router.post("/reset_password")
async def reset_password(
    body: dict = Body(...),
    service: UsersService = Depends(get_users_service),
):
    # The webportal (and the Java API) identify the account by email; a
    # login is accepted as well.
    email = body.get("email")
    login = body.get("login")
    if not email and not login:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, detail="Missing email")
    try:
        user = User(email=email) if email else service.get_user(login)
        await service.reset_password(user)
    except Exception as exc:
        raise _err(exc)


@router.post("")
async def create_user(
    user: User,
    mailing_list: bool = Query(default=True, alias="mailing-list"),
    admin_email: bool = Query(default=True, alias="admin-mail"),
    is_admin: bool = Depends(is_optional_admin),
    service: UsersService = Depends(get_users_service),
):
    # An admin creates an active account directly; anyone else self-registers an
    # inactive account that must be confirmed through the email-validation flow.
    user.status = UserState.active.value if is_admin else UserState.inactive.value
    try:
        created = await service.create_user(
            user, mailing_list=mailing_list, send_admin_email=admin_email
        )
        return created.model_dump(exclude_none=True)
    except Exception as exc:
        raise _err(exc)


@router.get("/{login}")
async def get_user(
    login: str,
    admin_user: User = Depends(get_admin_user),
    service: UsersService = Depends(get_users_service),
):
    try:
        user = service.get_user(login)
        return user.model_dump(exclude_none=True)
    except Exception as exc:
        raise _err(exc)


@router.put("/{login}")
async def modify_user(
    login: str,
    user: User,
    admin_user: User = Depends(get_admin_user),
    service: UsersService = Depends(get_users_service),
):
    try:
        user.login = login
        await service.modify_user(user)
    except Exception as exc:
        raise _err(exc)


@router.delete("/activate/files")
async def delete_activation_files(
    admin_user: User = Depends(get_admin_user),
    service: UsersService = Depends(get_users_service),
):
    service.purge_expired_activation_files()


@router.delete("/{login}")
async def delete_user(
    login: str,
    mailing_list: bool = Query(default=True, alias="mailing-list"),
    admin_user: User = Depends(get_admin_user),
    service: UsersService = Depends(get_users_service),
):
    # The admin route hard-deletes the LDAP account (admin=True), matching the
    # original Java behavior; self-service deletion (/user) only deactivates.
    try:
        user = User(login=login)
        await service.delete_user(user, admin=True, mailing_list=mailing_list)
    except Exception as exc:
        raise _err(exc)
