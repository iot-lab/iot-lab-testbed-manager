# SPDX-FileCopyrightText: 2026 Inria
# SPDX-License-Identifier: AGPL-3.0-or-later

import logging
import re
import secrets
from collections.abc import Callable

from fastapi import Cookie, Depends, HTTPException, Request, status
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
from app.core.access_log import AUTH_LOGIN, AUTH_SCHEME
from app.core.auth_cache import get_auth_cache
from app.core.config import Settings, get_settings
from app.core.deps import get_ldap_client, get_tokens_service
from app.core.scopes import FORBIDDEN_IN_TOKENS
from app.core.session import SESSION_STATE, SessionState, check_origin
from app.core.tokens import InvalidToken, TokenClaims, verify
from app.schemas.user import User
from app.services.tokens_service import TokensService

logger = logging.getLogger(__name__)

# Form of a login accepted by the authentication: wider than the rule of
# the account creation (LOGIN_PATTERN), legacy uids and radio_upload_user
# included; no space, which LDAP would drop around a DN value
AUTH_LOGIN_PATTERN = r"[a-z0-9._-]{1,64}"

_basic_optional = HTTPBasic(auto_error=False)
_bearer_optional = HTTPBearer(auto_error=False)


def _ldap_unavailable(login: str, exc: Exception) -> HTTPException:
    """An LDAP outage must not look like a wrong password: log it, answer 503."""
    logger.error("LDAP unavailable while authenticating %s: %s", login, exc)
    return HTTPException(
        status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
        detail="Authentication service unavailable",
    )


def _invalid_credentials() -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Invalid credentials",
        headers={"WWW-Authenticate": "Basic"},
    )


def _invalid_token() -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Invalid token",
        headers={"WWW-Authenticate": 'Bearer error="invalid_token"'},
    )


def _looks_like_token(value: str) -> bool:
    """A JWT has exactly two dots; a password may too, so the signature
    decides"""
    return value.count(".") == 2


def _token_account(claims: TokenClaims, ldap_client: LdapClient) -> User:
    """The user entry of a token's login: an LDAP read (no bind), cached
    like the authentications. An account deactivated since the token was
    issued is refused."""
    cache = get_auth_cache()
    user = cache.get_token_user(claims.sub, claims.jti)
    if user is not None:
        return user
    try:
        user = ldap_client.get_user(claims.sub)
    except (LdapUnavailableError, *LDAP_UNAVAILABLE_ERRORS) as exc:
        raise _ldap_unavailable(claims.sub, exc) from exc
    except LdapException as exc:
        logger.info("Token refused for %s: %s", claims.sub, exc)
        raise _invalid_token() from exc
    if not user.is_active:
        logger.info("Token refused for %s: account inactive", claims.sub)
        raise _invalid_token()
    cache.put_token_user(claims.sub, claims.jti, user)
    return user


def _record(request: Request | None, login: str, scheme: str) -> None:
    """The verified login and the scheme that authenticated the request,
    for the access log (never the token nor the password)"""
    if request is not None:
        setattr(request.state, AUTH_LOGIN, login)
        setattr(request.state, AUTH_SCHEME, scheme)


def _token_user(
    request: Request,
    scheme: str,
    claims: TokenClaims,
    kind: str,
    ldap_client: LdapClient,
    tokens: TokensService,
) -> User:
    """User of a verified token: of the expected kind and still in the
    user's store. A session has every right of the user; a personal token
    its scopes, never account nor tokens."""
    if claims.kind != kind or not tokens.is_valid(claims):
        raise _invalid_token()
    user = _token_account(claims, ldap_client)
    scopes = None if kind == "session" else claims.scopes - FORBIDDEN_IN_TOKENS
    tokens.touch(claims)
    _record(request, claims.sub, scheme)
    return user.model_copy(update={"scopes": scopes})


def get_token_user(
    request: Request,
    iotlab_session: str | None = Cookie(None),
    basic: HTTPBasicCredentials | None = Depends(_basic_optional),
    bearer: HTTPAuthorizationCredentials | None = Depends(_bearer_optional),
    ldap_client: LdapClient = Depends(get_ldap_client),
    settings: Settings = Depends(get_settings),
    tokens: TokensService = Depends(get_tokens_service),
) -> User | None:
    """User of the token of the request, in this order: the portal session
    cookie, a Bearer token, a Basic password that is a token. None when
    the request has none of them (a Basic password); 401 when the token is
    not valid.

    A session cookie that is not valid while an Authorization header is
    sent is ignored: the header decides (a stale cookie of the portal must
    not shadow the credentials of the request).
    """
    has_header = basic is not None or bearer is not None
    if iotlab_session:
        try:
            claims = verify(iotlab_session, settings)
        except InvalidToken:
            if not has_header:
                raise _invalid_token()
        else:
            try:
                user = _token_user(
                    request, "cookie", claims, "session", ldap_client, tokens
                )
            except HTTPException:
                if not has_header:
                    raise
            else:
                check_origin(request)
                setattr(
                    request.state,
                    SESSION_STATE,
                    SessionState(claims=claims, tokens=tokens, settings=settings),
                )
                return user
    if bearer is not None:
        try:
            claims = verify(bearer.credentials, settings)
        except InvalidToken:
            raise _invalid_token()
        return _token_user(request, "bearer", claims, "personal", ldap_client, tokens)
    if basic is not None and _looks_like_token(basic.password):
        try:
            claims = verify(basic.password, settings)
        except InvalidToken:
            # a password with two dots: the LDAP bind decides
            return None
        if claims.sub != basic.username:
            raise _invalid_token()
        return _token_user(
            request, "basic-token", claims, "personal", ldap_client, tokens
        )
    return None


def get_current_user(
    credentials: HTTPBasicCredentials | None = Depends(_basic_optional),
    ldap_client: LdapClient = Depends(get_ldap_client),
    token_user: User | None = Depends(get_token_user),
    request: Request = None,  # type: ignore[assignment]
) -> User:
    """The authenticated user: by a token (get_token_user), else by a Basic
    password bound to LDAP (scopes None: every right of the user).

    FastAPI always passes the request; the defaults of token_user and
    request only serve direct calls (unit tests), hence the checks."""
    if isinstance(token_user, User):
        return token_user
    if credentials is None:
        raise _invalid_credentials()
    login = credentials.username
    password = credentials.password

    user = authenticate_password(login, password, ldap_client)
    _record(request, user.login or login, "basic")
    return user


def resolve_login(login: str, ldap_client: LdapClient) -> str:
    """The login of a login or an email; 503 when LDAP is down"""
    try:
        return ldap_client.resolve_login(login)
    except (LdapUnavailableError, *LDAP_UNAVAILABLE_ERRORS) as exc:
        raise _ldap_unavailable(login, exc) from exc
    except LdapException:
        return login


def authenticate_password(
    login: str, password: str, ldap_client: LdapClient, cached: bool = True
) -> User:
    """The user of a login (or an email) and its password: an LDAP bind,
    cached for auth_cache_seconds. 401 when refused, 503 when LDAP is down.

    cached=False always binds: for the issuance of a token or a session, an
    old password (changed within the cache time) must never be accepted."""
    if login != login.lower():
        raise _invalid_credentials()

    cache = get_auth_cache()
    hit = cache.get_user(login, password) if cached else None
    if hit is not None:
        return hit
    try:
        resolved = ldap_client.resolve_login(login)
        if not re.fullmatch(AUTH_LOGIN_PATTERN, resolved):
            # LDAP would bind "alice " as alice: a login of another form
            # must not bind, nor escape the rate limit of its login
            logger.info("Authentication refused, invalid login %r", resolved[:64])
            raise _invalid_credentials()
        ldap_client.bind_user(resolved, password)
        user = ldap_client.get_user(resolved)
    except (LdapUnavailableError, *LDAP_UNAVAILABLE_ERRORS) as exc:
        raise _ldap_unavailable(login, exc) from exc
    except LdapException as exc:
        logger.info("Authentication refused for %s: %s", login, exc)
        raise _invalid_credentials()
    cache.put_user(login, password, user)
    return user


def require_scopes(*scopes: str) -> Callable[..., User]:
    """Dependency returning the authenticated user when it holds one of the
    scopes (alternatives), 403 else; a user without scopes (session,
    password) holds them all."""

    def dependency(current_user: User = Depends(get_current_user)) -> User:
        if current_user.scopes is not None and current_user.scopes.isdisjoint(scopes):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Token scope required: " + " or ".join(scopes),
            )
        return current_user

    return dependency


def _has_admin_scope(user: User) -> bool:
    return user.scopes is None or "admin" in user.scopes


def _is_admin(ldap_client: LdapClient, login: str) -> bool:
    """Admin group membership, cached like the authentication."""
    cache = get_auth_cache()
    cached = cache.get_admin(login)
    if cached is not None:
        return cached
    is_admin = ldap_client.is_user_admin(login)
    cache.put_admin(login, is_admin)
    return is_admin


def is_admin_login(ldap_client: LdapClient, login: str) -> bool:
    """Admin group membership of a login (cached); 503 when LDAP is down,
    False on another LDAP error"""
    try:
        return _is_admin(ldap_client, login)
    except (LdapUnavailableError, *LDAP_UNAVAILABLE_ERRORS) as exc:
        raise _ldap_unavailable(login, exc) from exc
    except LdapException as exc:
        logger.warning("Admin check failed for %s: %s", login, exc)
        return False


def get_admin_user(
    current_user: User = Depends(get_current_user),
    ldap_client: LdapClient = Depends(get_ldap_client),
) -> User:
    if not _has_admin_scope(current_user):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Token scope required: admin",
        )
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
    to the service). Never raises: an LDAP failure means "not admin", so
    does a personal token without the admin scope.
    """
    if not _has_admin_scope(current_user):
        return False
    try:
        return _is_admin(ldap_client, current_user.login or "")
    except Exception:  # noqa: BLE001 - degrade to a regular user on LDAP errors
        logger.warning("Admin lookup failed for %s", current_user.login, exc_info=True)
        return False


def is_optional_admin(
    request: Request,
    iotlab_session: str | None = Cookie(None),
    credentials: HTTPBasicCredentials | None = Depends(_basic_optional),
    bearer: HTTPAuthorizationCredentials | None = Depends(_bearer_optional),
    ldap_client: LdapClient = Depends(get_ldap_client),
    settings: Settings = Depends(get_settings),
    tokens: TokensService = Depends(get_tokens_service),
) -> bool:
    """Return True only for valid admin credentials; never raises.

    Used by endpoints that allow anonymous access but behave differently for
    admins (e.g. public self-registration creates inactive accounts, while an
    admin creates active ones). The credentials of get_current_user: the
    portal session, a personal token with the admin scope or a Basic
    password, then the admin group. Credentials that are not valid (a stale
    cookie of the portal included) mean anonymous: False, never 401.
    """
    try:
        token_user = get_token_user(
            request, iotlab_session, credentials, bearer, ldap_client, settings, tokens
        )
    except HTTPException:
        return False
    if token_user is not None:
        if not _has_admin_scope(token_user):
            return False
        try:
            return _is_admin(ldap_client, token_user.login or "")
        except Exception:  # noqa: BLE001 - degrade to anonymous on LDAP errors
            logger.warning(
                "Admin lookup failed for %s", token_user.login, exc_info=True
            )
            return False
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
    """The streaming proxy of the measures, authenticated by the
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
