# SPDX-FileCopyrightText: 2026 Inria
# SPDX-License-Identifier: AGPL-3.0-or-later

import logging
import secrets

from fastapi import Depends, HTTPException, status
from fastapi.security import (
    HTTPAuthorizationCredentials,
    HTTPBasic,
    HTTPBasicCredentials,
    HTTPBearer,
)

from app.clients.ldap_client import (
    LDAP_UNAVAILABLE_ERRORS,
    LdapClient,
    LdapException,
    LdapUnavailableError,
)
from app.core.auth_cache import get_auth_cache
from app.core.config import Settings, get_settings
from app.core.deps import get_ldap_client
from app.schemas.user import User

logger = logging.getLogger(__name__)

_basic = HTTPBasic()
_basic_optional = HTTPBasic(auto_error=False)
_bearer_optional = HTTPBearer(auto_error=False)


def _ldap_unavailable(login: str, exc: Exception) -> HTTPException:
    """An LDAP outage must not look like a wrong password: log it, answer 503."""
    logger.error("LDAP unavailable while authenticating %s: %s", login, exc)
    return HTTPException(
        status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
        detail="Authentication service unavailable",
    )


def get_current_user(
    credentials: HTTPBasicCredentials = Depends(_basic),
    ldap_client: LdapClient = Depends(get_ldap_client),
) -> User:
    login = credentials.username
    password = credentials.password

    if login != login.lower():
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid credentials",
            headers={"WWW-Authenticate": "Basic"},
        )

    cache = get_auth_cache()
    cached = cache.get_user(login, password)
    if cached is not None:
        return cached
    try:
        resolved = ldap_client.resolve_login(login)
        ldap_client.bind_user(resolved, password)
        user = ldap_client.get_user(resolved)
    except (LdapUnavailableError, *LDAP_UNAVAILABLE_ERRORS) as exc:
        raise _ldap_unavailable(login, exc) from exc
    except LdapException as exc:
        logger.info("Authentication refused for %s: %s", login, exc)
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid credentials",
            headers={"WWW-Authenticate": "Basic"},
        )
    cache.put_user(login, password, user)
    return user


def _is_admin(ldap_client: LdapClient, login: str) -> bool:
    """Admin group membership, cached like the authentication."""
    cache = get_auth_cache()
    cached = cache.get_admin(login)
    if cached is not None:
        return cached
    is_admin = ldap_client.is_user_admin(login)
    cache.put_admin(login, is_admin)
    return is_admin


def get_admin_user(
    current_user: User = Depends(get_current_user),
    ldap_client: LdapClient = Depends(get_ldap_client),
) -> User:
    try:
        if not _is_admin(ldap_client, current_user.login or ""):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Admin role required",
            )
    except (LdapUnavailableError, *LDAP_UNAVAILABLE_ERRORS) as exc:
        raise _ldap_unavailable(current_user.login or "", exc) from exc
    except LdapException as exc:
        logger.warning("Admin check failed for %s: %s", current_user.login, exc)
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=str(exc),
        )
    return current_user


def get_radio_uploader(
    current_user: User = Depends(get_current_user),
    ldap_client: LdapClient = Depends(get_ldap_client),
    settings: Settings = Depends(get_settings),
) -> User:
    """Who may upload radio measures: the account of the campaigns of
    iot-lab-radio (radio_upload_user), or an admin."""
    if settings.radio_upload_user and current_user.login == settings.radio_upload_user:
        return current_user
    return get_admin_user(current_user, ldap_client)


def is_current_user_admin(
    current_user: User = Depends(get_current_user),
    ldap_client: LdapClient = Depends(get_ldap_client),
) -> bool:
    """True when the authenticated user belongs to the admin group.

    For routes open to every user where admins may act on other users'
    experiments (the Java resources computed isUserInRole(ADMIN) and passed it
    to the service). Never raises: an LDAP failure means "not admin".
    """
    try:
        return _is_admin(ldap_client, current_user.login or "")
    except Exception:  # noqa: BLE001 - degrade to a regular user on LDAP errors
        logger.warning("Admin lookup failed for %s", current_user.login, exc_info=True)
        return False


def is_optional_admin(
    credentials: HTTPBasicCredentials | None = Depends(_basic_optional),
    ldap_client: LdapClient = Depends(get_ldap_client),
) -> bool:
    """Return True only for valid admin credentials; never raises.

    Used by endpoints that allow anonymous access but behave differently for
    admins (e.g. public self-registration creates inactive accounts, while an
    admin creates active ones).
    """
    if credentials is None:
        return False
    login = credentials.username
    if login != login.lower():
        return False
    try:
        resolved = ldap_client.resolve_login(login)
        ldap_client.bind_user(resolved, credentials.password)
        return ldap_client.is_user_admin(resolved)
    except (LdapUnavailableError, *LDAP_UNAVAILABLE_ERRORS) as exc:
        logger.error("LDAP unavailable while checking admin %s: %s", login, exc)
        return False
    except LdapException:
        return False


def require_streaming_proxy(
    credentials: HTTPAuthorizationCredentials | None = Depends(_bearer_optional),
    settings: Settings = Depends(get_settings),
) -> None:
    """The ingest proxy of the streamed measures, authenticated by the
    shared streaming_admin_token (Bearer): routes giving the experiment
    tokens and the destination secrets of any user. Refused when the token
    is not set."""
    if (
        not settings.streaming_admin_token
        or credentials is None
        or not secrets.compare_digest(
            credentials.credentials.encode(), settings.streaming_admin_token.encode()
        )
    ):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid credentials",
            headers={"WWW-Authenticate": "Bearer"},
        )
