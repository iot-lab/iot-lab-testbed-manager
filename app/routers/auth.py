# SPDX-FileCopyrightText: 2026 Inria
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Personal tokens and portal session

/auth/token and /auth/session take the password (one LDAP bind, rate
limited per login and client address); /user/tokens manages the tokens of
a user authenticated by the session or the password, never by a token
(the tokens right is never in a token). The endpoints are sync: the
writes of the tokens store take a lock.
"""

import logging
from datetime import UTC, datetime

from fastapi import APIRouter, Cookie, Depends, HTTPException, Request, Response, status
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
from app.core.config import Settings, get_settings
from app.core.deps import get_ldap_client, get_tokens_service
from app.core.rate_limit import get_login_limiter
from app.core.scopes import DEFAULT_SCOPES, PERSONAL_SCOPES
from app.core.security import (
    authenticate_password,
    is_admin_login,
    require_scopes,
    resolve_login,
)
from app.core.session import (
    SESSION_COOKIE,
    check_origin,
    clear_session_cookie,
    open_session,
    set_session_cookie,
)
from app.core.tokens import InvalidToken, check_key, jwks, verify
from app.schemas.token import (
    SessionRequest,
    TokenCreate,
    TokenCreated,
    TokenInfo,
    TokenRequest,
    parse_expires,
)
from app.schemas.user import User
from app.services.tokens_service import TokensService

router = APIRouter(prefix="/auth", tags=["auth"])
tokens_router = APIRouter(prefix="/user/tokens", tags=["user"])
logger = logging.getLogger(__name__)

_basic_optional = HTTPBasic(auto_error=False)
_bearer_optional = HTTPBearer(auto_error=False)


def _require_enabled(settings: Settings) -> None:
    if not check_key(settings):
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "tokens disabled")


def _rate_limit(request: Request, login: str, ldap_client: LdapClient) -> None:
    """Per login (an email counts as its login) and per client address"""
    client = request.client.host if request.client else "-"
    wait = get_login_limiter().hit(resolve_login(login, ldap_client), client)
    if wait:
        logger.warning("Login rate limit reached for %s from %s", login, client)
        raise HTTPException(
            status.HTTP_429_TOO_MANY_REQUESTS,
            "Too many logins, retry later",
            headers={"Retry-After": str(wait)},
        )


def _login(
    request: Request, login: str, password: str, ldap_client: LdapClient
) -> tuple[User, int]:
    """The user of a password and its uidNumber, rate limited; always an
    LDAP bind, never the auth cache"""
    _rate_limit(request, login, ldap_client)
    user = authenticate_password(login, password, ldap_client, cached=False)
    # for the access log, as app.core.security records an authentication
    setattr(request.state, AUTH_LOGIN, user.login or login)
    setattr(request.state, AUTH_SCHEME, "password")
    return user, _uid(ldap_client, user.login or login)


def _uid(ldap_client: LdapClient, login: str) -> int:
    try:
        return ldap_client.get_uid_number(login)
    except (LdapUnavailableError, LdapException, *LDAP_UNAVAILABLE_ERRORS) as exc:
        logger.error("uidNumber of %s not read: %s", login, exc)
        raise HTTPException(
            status.HTTP_503_SERVICE_UNAVAILABLE, "Authentication service unavailable"
        ) from exc


def _invalid_token() -> HTTPException:
    return HTTPException(
        status.HTTP_401_UNAUTHORIZED,
        "Invalid token",
        headers={"WWW-Authenticate": 'Bearer error="invalid_token"'},
    )


def _scopes(asked: list[str] | None, login: str, ldap_client: LdapClient) -> frozenset:
    """422 for a scope a personal token can't carry, 403 for admin when
    the user is not an admin"""
    if asked is None:
        return DEFAULT_SCOPES
    scopes = frozenset(asked)
    if not scopes:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "No scope asked")
    refused = scopes - PERSONAL_SCOPES
    if refused:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_CONTENT,
            "Scopes refused in a personal token: " + ", ".join(sorted(refused)),
        )
    if "admin" in scopes and not is_admin_login(ldap_client, login):
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Admin role required")
    return scopes


def _create(
    body: TokenCreate,
    login: str,
    uid: int,
    ldap_client: LdapClient,
    tokens: TokensService,
) -> TokenCreated:
    try:
        # whole seconds, the precision of the exp claim
        now = datetime.now(UTC).replace(microsecond=0)
        expires = parse_expires(body.expires, now)
    except ValueError as exc:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, str(exc)) from exc
    scopes = _scopes(body.scopes, login, ldap_client)
    value, record = tokens.create(login, uid, body.name, scopes, expires, "personal")
    logger.info(
        "Token %s (%r) of %s created, scopes %s, expires %s",
        record["jti"],
        body.name,
        login,
        " ".join(record["scopes"]),
        record["expires"] or "never",
    )
    return TokenCreated(
        token=value,
        jti=record["jti"],
        name=record["name"],
        scopes=record["scopes"],
        expires=record["expires"],
    )


@router.post("/token", response_model=TokenCreated)
def create_token(
    body: TokenRequest,
    request: Request,
    basic: HTTPBasicCredentials | None = Depends(_basic_optional),
    ldap_client: LdapClient = Depends(get_ldap_client),
    settings: Settings = Depends(get_settings),
    tokens: TokensService = Depends(get_tokens_service),
) -> TokenCreated:
    """A personal token from the password, in the body or a Basic header"""
    _require_enabled(settings)
    if body.login and body.password:
        login, password = body.login, body.password
    elif basic is not None:
        login, password = basic.username, basic.password
    else:
        raise HTTPException(
            status.HTTP_401_UNAUTHORIZED,
            "Invalid credentials",
            headers={"WWW-Authenticate": "Basic"},
        )
    user, uid = _login(request, login, password, ldap_client)
    return _create(body, user.login or login, uid, ldap_client, tokens)


@router.delete("/token", status_code=status.HTTP_204_NO_CONTENT)
def revoke_token(
    bearer: HTTPAuthorizationCredentials | None = Depends(_bearer_optional),
    settings: Settings = Depends(get_settings),
    tokens: TokensService = Depends(get_tokens_service),
) -> None:
    """The personal token of the Bearer header revokes itself"""
    if bearer is None:
        raise _invalid_token()
    try:
        claims = verify(bearer.credentials, settings)
    except InvalidToken as exc:
        raise _invalid_token() from exc
    if claims.kind != "personal" or not tokens.revoke(claims.sub, claims.jti):
        raise _invalid_token()
    logger.info("Token %s of %s revoked by itself", claims.jti, claims.sub)


@router.post("/session")
def open_portal_session(
    body: SessionRequest,
    request: Request,
    response: Response,
    ldap_client: LdapClient = Depends(get_ldap_client),
    settings: Settings = Depends(get_settings),
    tokens: TokensService = Depends(get_tokens_service),
) -> dict:
    """Portal login: sets the session cookie, returns the user"""
    _require_enabled(settings)
    check_origin(request)
    user, uid = _login(request, body.login, body.password, ldap_client)
    login = user.login or body.login
    value, max_age = open_session(tokens, login, uid)
    set_session_cookie(response, value, max_age, settings)
    logger.info("Session of %s opened", login)
    return user.model_dump(exclude_none=True)


@router.delete("/session", status_code=status.HTTP_204_NO_CONTENT)
def close_portal_session(
    request: Request,
    iotlab_session: str | None = Cookie(None, alias=SESSION_COOKIE),
    settings: Settings = Depends(get_settings),
    tokens: TokensService = Depends(get_tokens_service),
) -> Response:
    """Portal logout: revokes the session of the cookie, clears the cookie"""
    if iotlab_session:
        check_origin(request)
        try:
            claims = verify(iotlab_session, settings)
        except InvalidToken:
            pass
        else:
            if claims.kind == "session" and tokens.revoke(claims.sub, claims.jti):
                logger.info("Session of %s closed", claims.sub)
    response = Response(status_code=status.HTTP_204_NO_CONTENT)
    clear_session_cookie(response, settings)
    return response


@router.get("/jwks.json")
def get_jwks(settings: Settings = Depends(get_settings)) -> dict:
    """Public key of the tokens, empty when they are disabled"""
    return jwks(settings)


@tokens_router.get("", response_model=list[TokenInfo])
def list_tokens(
    current_user: User = Depends(require_scopes("tokens")),
    tokens: TokensService = Depends(get_tokens_service),
) -> list[dict]:
    """Valid tokens and sessions of the user, without their values"""
    return tokens.list(current_user.login or "")


@tokens_router.post("", response_model=TokenCreated)
def create_user_token(
    body: TokenCreate,
    request: Request,
    current_user: User = Depends(require_scopes("tokens")),
    basic: HTTPBasicCredentials | None = Depends(_basic_optional),
    ldap_client: LdapClient = Depends(get_ldap_client),
    settings: Settings = Depends(get_settings),
    tokens: TokensService = Depends(get_tokens_service),
) -> TokenCreated:
    """A personal token for the session or the password; a password is
    bound again, never taken from the auth cache"""
    _require_enabled(settings)
    if getattr(request.state, AUTH_SCHEME, None) == "basic" and basic is not None:
        authenticate_password(basic.username, basic.password, ldap_client, cached=False)
    login = current_user.login or ""
    return _create(body, login, _uid(ldap_client, login), ldap_client, tokens)


@tokens_router.delete("/{jti}", status_code=status.HTTP_204_NO_CONTENT)
def delete_user_token(
    jti: str,
    current_user: User = Depends(require_scopes("tokens")),
    tokens: TokensService = Depends(get_tokens_service),
) -> None:
    login = current_user.login or ""
    if not tokens.revoke(login, jti):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Token not found")
    logger.info("Token %s of %s revoked", jti, login)
