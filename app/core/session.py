# SPDX-FileCopyrightText: 2026 Inria
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Portal session: the iotlab_session cookie, its sliding renewal and its
CSRF check

The cookie holds a token of kind session (HttpOnly, SameSite=Strict, path
of the API, Max-Age 30 days). A request authenticated by a session issued
more than a day ago gets a new cookie (SessionRenewalMiddleware): a new
session with the same auth_time, the old one valid one minute more (the
requests sent in parallel with it). A session never
lives past auth_time + 1 year: the user logs in again with the password.

A state-changing request authenticated by the cookie whose Origin header is
not the API's own origin is refused (check_origin), on top of SameSite.
"""

import logging
import time
from dataclasses import dataclass
from datetime import UTC, datetime

from fastapi import HTTPException, Request, Response, status
from starlette.concurrency import run_in_threadpool
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app.core.config import Settings
from app.core.tokens import TokenClaims
from app.services.tokens_service import TokensService

logger = logging.getLogger(__name__)

SESSION_COOKIE = "iotlab_session"
SESSION_MAX_AGE_SECONDS = 30 * 86400
SESSION_RENEW_AFTER_SECONDS = 86400
SESSION_LIFETIME_SECONDS = 365 * 86400
# The old session of a renewal stays valid this long
RENEW_GRACE_SECONDS = 60
SESSION_NAME = "portal"
# Key of the request state: the session that authenticated the request
SESSION_STATE = "session"

UNSAFE_METHODS = frozenset({"POST", "PUT", "PATCH", "DELETE"})


@dataclass(frozen=True)
class SessionState:
    claims: TokenClaims
    tokens: TokensService
    settings: Settings


def _path(settings: Settings) -> str:
    return settings.api_prefix or "/"


def set_session_cookie(
    response: Response, value: str, max_age: int, settings: Settings
) -> None:
    response.set_cookie(
        SESSION_COOKIE,
        value,
        max_age=max_age,
        path=_path(settings),
        secure=settings.session_cookie_secure,
        httponly=True,
        samesite="strict",
    )


def clear_session_cookie(response: Response, settings: Settings) -> None:
    response.delete_cookie(
        SESSION_COOKIE,
        path=_path(settings),
        secure=settings.session_cookie_secure,
        httponly=True,
        samesite="strict",
    )


def open_session(
    tokens: TokensService,
    login: str,
    uid: int,
    auth_time: int | None = None,
) -> tuple[str, int]:
    """A new session (blocking: a write of the tokens store); its value and
    the Max-Age of its cookie. Up to 30 days, never past auth_time + 1 year."""
    now = int(time.time())
    auth = now if auth_time is None else auth_time
    exp = min(now + SESSION_MAX_AGE_SECONDS, auth + SESSION_LIFETIME_SECONDS)
    value, _ = tokens.create(
        login,
        uid,
        SESSION_NAME,
        frozenset(),
        datetime.fromtimestamp(exp, UTC),
        "session",
        auth_time=auth,
    )
    return value, exp - now


def renewal_due(claims: TokenClaims, now: int) -> bool:
    return (
        now - claims.iat > SESSION_RENEW_AFTER_SECONDS
        and claims.auth_time + SESSION_LIFETIME_SECONDS > now
    )


def renew_session(session: SessionState) -> tuple[str, int] | None:
    """Replace a session by a new one (blocking). The old one stays valid
    RENEW_GRACE_SECONDS more, for the requests sent in parallel with it.
    None when another request renewed it first or it was revoked (logout,
    password change): only the request that shortens the old session opens
    the new one."""
    claims = session.claims
    if not session.tokens.shorten(claims.sub, claims.jti, RENEW_GRACE_SECONDS):
        return None
    return open_session(session.tokens, claims.sub, claims.uid, claims.auth_time)


def own_origin(request: Request) -> str:
    """Scheme and host of the request, the scheme as uvicorn's proxy headers
    give it (X-Forwarded-Proto of a trusted proxy)"""
    return f"{request.url.scheme}://{request.url.netloc}"


def check_origin(request: Request) -> None:
    """403 for a state-changing request from another origin (the browser
    sends Origin on every cross-origin request and on same-origin ones but
    GET and HEAD)"""
    if request.method not in UNSAFE_METHODS:
        return
    origin = request.headers.get("origin")
    if origin is not None and origin != own_origin(request):
        logger.info("Session request refused, foreign origin %r", origin[:100])
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Foreign origin refused for the session cookie",
        )


def _cookie_header(value: str, max_age: int, settings: Settings) -> bytes:
    response = Response()
    set_session_cookie(response, value, max_age, settings)
    return response.headers["set-cookie"].encode("latin-1")


class SessionRenewalMiddleware:
    """Adds the cookie of a renewed session to the response of a request
    authenticated by a session due for renewal (SESSION_STATE, set by the
    authentication). Any response, errors included: the old session ends
    a minute after the renewal."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        state = scope.setdefault("state", {})

        async def send_wrapper(message: Message) -> None:
            if message["type"] == "http.response.start":
                session = state.get(SESSION_STATE)
                if isinstance(session, SessionState) and renewal_due(
                    session.claims, int(time.time())
                ):
                    header = await self._renew(session)
                    if header is not None:
                        headers = list(message.get("headers", []))
                        headers.append((b"set-cookie", header))
                        message = {**message, "headers": headers}
            await send(message)

        await self.app(scope, receive, send_wrapper)

    @staticmethod
    async def _renew(session: SessionState) -> bytes | None:
        try:
            renewed = await run_in_threadpool(renew_session, session)
        except Exception:  # noqa: BLE001 - the response is sent anyway
            logger.warning(
                "Session of %s not renewed", session.claims.sub, exc_info=True
            )
            return None
        if renewed is None:
            return None
        logger.info("Session of %s renewed", session.claims.sub)
        value, max_age = renewed
        return _cookie_header(value, max_age, session.settings)
