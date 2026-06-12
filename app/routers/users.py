"""Users router — admin user management (path prefix /users)."""

import logging

from fastapi import APIRouter, Body, Depends, HTTPException, Query, status

from app.core.deps import get_users_service
from app.core.security import get_admin_user
from app.schemas.user import SendEmailRequest, User
from app.services.users_service import UsersService

router = APIRouter(prefix="/users", tags=["users"])
logger = logging.getLogger(__name__)


def _err(exc: Exception) -> HTTPException:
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
        return {"items": [u.model_dump(exclude_none=True) for u in users]}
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
    login = body.get("login")
    if not login:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, detail="Missing login")
    try:
        user = service.get_user(login)
        await service.reset_password(user)
    except Exception as exc:
        raise _err(exc)


@router.post("")
async def create_user(
    user: User,
    mailing_list: bool = Query(default=False),
    admin_user: User = Depends(get_admin_user),
    service: UsersService = Depends(get_users_service),
):
    try:
        created = await service.create_user(
            user, mailing_list=mailing_list, send_admin_email=True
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
    admin: bool = Query(default=False),
    mailing_list: bool = Query(default=False),
    admin_user: User = Depends(get_admin_user),
    service: UsersService = Depends(get_users_service),
):
    try:
        user = User(login=login)
        await service.delete_user(user, admin=admin, mailing_list=mailing_list)
    except Exception as exc:
        raise _err(exc)
