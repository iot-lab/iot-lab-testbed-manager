# SPDX-FileCopyrightText: 2026 Inria
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Users router — admin user management (path prefix /users)."""

import logging
import re

from fastapi import (
    APIRouter,
    BackgroundTasks,
    Body,
    Depends,
    HTTPException,
    Query,
    Request,
    status,
)
from starlette.exceptions import HTTPException as StarletteHTTPException

from app.core.config import Settings, get_settings
from app.core.deps import get_destinations_service, get_users_service
from app.core.errors import error_detail
from app.core.rate_limit import (
    RESET_CONFIRM_BY_CLIENT,
    RESET_CONFIRM_BY_LOGIN,
    RESET_REQUEST_BY_CLIENT,
    RESET_TABLE_FULL,
    Decision,
)
from app.core.security import (
    get_admin_user,
    is_optional_admin,
    require_streaming_proxy,
)
from app.schemas.common import NAME_PATTERN
from app.schemas.streaming import StreamingDestinationAccess
from app.schemas.user import (
    HASH_PATTERN,
    PasswordResetConfirm,
    SendEmailRequest,
    User,
    UserState,
)
from app.services.destinations_service import DestinationsService
from app.services.users_service import (
    RESET_LOGIN_PATTERN,
    InvalidResetCodeError,
    ResetDisabledError,
    UsersService,
)

router = APIRouter(prefix="/users", tags=["users"])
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


# Same answer for any account, known or not, active or not
RESET_REQUESTED = {
    "message": "If an active account matches, a password reset link was sent "
    "to its email address"
}
RESET_DISABLED = "Password reset disabled"
INVALID_RESET_LINK = "Invalid or expired reset link"


def _too_many(decision: Decision) -> HTTPException:
    return HTTPException(
        status.HTTP_429_TOO_MANY_REQUESTS,
        detail="Too many password reset requests, try again later",
        headers={"Retry-After": str(decision.retry_after or 60)},
    )


@router.post("/reset_password", status_code=status.HTTP_202_ACCEPTED)
async def request_password_reset(
    request: Request,
    background_tasks: BackgroundTasks,
    body: dict = Body(...),
    service: UsersService = Depends(get_users_service),
    settings: Settings = Depends(get_settings),
):
    """Mail a password reset link to the account of an email (the web
    portal) or a login. Changes nothing, answers the same for any account:
    the budget of the account, the lookup and the mail run after the
    answer. Only the limit of the client address answers 429."""
    if not settings.ldap_user_web_password:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, detail=RESET_DISABLED)
    email = body.get("email")
    login = body.get("login")
    if not isinstance(email, str) or not email.strip():
        email = None
    if not isinstance(login, str) or not login.strip():
        login = None
    if not email and not login:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, detail="Missing email")
    identifier = (email or login or "").strip().lower()
    if len(identifier) > 254:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, detail="Invalid email")
    client = request.client.host if request.client else "-"
    decision = RESET_REQUEST_BY_CLIENT.acquire(client)
    if decision.full:
        # Full of open windows: the same answer, no mail
        RESET_TABLE_FULL.warn("Password reset requests: client table full, no mail")
        return RESET_REQUESTED
    if not decision.allowed:
        raise _too_many(decision)
    background_tasks.add_task(
        service.request_password_reset,
        email=email.strip() if email else None,
        login=None if email else (login or "").strip(),
    )
    return RESET_REQUESTED


@router.post("/reset_password/confirm")
async def confirm_password_reset(
    request: Request,
    body: PasswordResetConfirm,
    service: UsersService = Depends(get_users_service),
    settings: Settings = Depends(get_settings),
):
    """New password of the account of a reset link"""
    if not settings.ldap_user_web_password:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, detail=RESET_DISABLED)
    client = request.client.host if request.client else "-"
    for limit, key in (
        (RESET_CONFIRM_BY_CLIENT, client),
        (RESET_CONFIRM_BY_LOGIN, body.login.strip().lower()),
    ):
        decision = limit.acquire(key)
        if not decision.allowed:
            raise _too_many(decision)
    try:
        await service.confirm_password_reset(
            body.login, body.expires, body.code, body.password
        )
    except InvalidResetCodeError:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, detail=INVALID_RESET_LINK)
    except ResetDisabledError:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, detail=RESET_DISABLED)
    except Exception as exc:
        raise _err(exc)


@router.post("/{login}/reset_password")
async def admin_reset_password(
    login: str,
    admin_user: User = Depends(get_admin_user),
    service: UsersService = Depends(get_users_service),
):
    """Admin reset: a generated password, mailed to the account"""
    try:
        if not re.match(RESET_LOGIN_PATTERN, login):
            raise ValueError("Invalid login")
        user = service.get_user(login)
        await service.reset_password(user)
        logger.info("Password of %s reset by %s", login, admin_user.login)
    except Exception as exc:
        raise _err(exc)


def _generate_users(nbusers: int, template: User, batch_group: str) -> list[User]:
    """Batch accounts <login>1..N (training sessions), as the Java resource did:
    names set to the login, email <login>@iot-lab.info, member of the batch
    group; password generated by the LDAP client."""
    users = []
    for index in range(1, nbusers + 1):
        login = f"{template.login or ''}{index}"
        user = template.model_copy(
            update={
                "login": login,
                "firstName": login,
                "lastName": login,
                "email": f"{login}@iot-lab.info",
                "groups": set(template.groups or set()) | {batch_group},
            }
        )
        users.append(user)
    return users


@router.post("")
async def create_user(
    user: User,
    nbusers: int = Query(default=1, ge=1),
    mailing_list: bool = Query(default=True, alias="mailing-list"),
    admin_email: bool = Query(default=True, alias="admin-mail"),
    is_admin: bool = Depends(is_optional_admin),
    service: UsersService = Depends(get_users_service),
    settings: Settings = Depends(get_settings),
):
    # An admin creates an active account directly; anyone else self-registers an
    # inactive account that must be confirmed through the email-validation flow.
    user.status = UserState.active.value if is_admin else UserState.inactive.value
    if nbusers > 1:
        if not is_admin:
            raise HTTPException(
                status.HTTP_405_METHOD_NOT_ALLOWED,
                detail="Multiple accounts creation is not allowed",
            )
        try:
            users = _generate_users(nbusers, user, settings.ldap_group_batch_name)
            created_list = await service.create_users_bulk(users)
            return [u.model_dump(exclude_none=True) for u in created_list]
        except Exception as exc:
            raise _err(exc)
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


@router.get(
    "/{login}/streaming/destinations",
    response_model=list[StreamingDestinationAccess],
    dependencies=[Depends(require_streaming_proxy)],
)
async def get_user_streaming_destinations(
    login: str,
    service: DestinationsService = Depends(get_destinations_service),
):
    """Destinations of a user with their secrets, for the streaming proxy
    (destination test, streaming admin token)"""
    try:
        if not login or not re.match(NAME_PATTERN, login):
            raise ValueError("Invalid login")
        return service.get_destinations_access(login)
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
        await service.modify_user(user, by=admin_user.login)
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
