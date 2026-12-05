# SPDX-FileCopyrightText: 2026 Inria
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Access log with the request duration, the authenticated login, the
authentication scheme and the User-Agent.

Uvicorn's access log has neither the duration nor the login: a slow OAR or
site manager call and who sent a request can only be told from the
application. This middleware replaces it with one line per HTTP request (wrapped here):

    <client> "<METHOD> <path>?<query>" <status> <duration>ms <login>
        <scheme> "<user-agent>"

The login is the one claimed in the Basic authorization header; whether it
authenticated shows in the status (401 when it did not). The scheme is the
one of the authorization header (basic, bearer, other), cookie for the
session cookie of the portal without that header, or none: with the
User-Agent, it tells which clients still send a password before the tokens.
A token is never written, nor the login it claims (verified later).
The login and the User-Agent come from the client: they are escaped
(printable ASCII kept, the rest as \\xNN) so that they can't forge fields or
lines, and the User-Agent is cut to USER_AGENT_MAX characters.
"""

import base64
import binascii
import logging
import re
import time

from starlette.types import ASGIApp, Message, Receive, Scope, Send

logger = logging.getLogger("app.access")

USER_AGENT_MAX = 200
_SCHEME = re.compile(rb"[A-Za-z0-9-]{1,20}")
SESSION_COOKIE = b"iotlab_session"


def _header(scope: Scope, name: bytes) -> bytes | None:
    for key, value in scope.get("headers", []):
        if key == name:
            return value
    return None


def _escape(text: str, quoted: bool) -> str:
    """Printable ASCII kept, the rest as \\xNN; in a quoted field the space
    stays, the quote and the backslash are escaped"""
    out = []
    for char in text:
        if quoted and char in '"\\':
            out.append("\\" + char)
        elif "!" <= char <= "~" or (quoted and char == " "):
            out.append(char)
        else:
            out.append(f"\\x{ord(char):02x}")
    return "".join(out)


def _has_session_cookie(scope: Scope) -> bool:
    cookies = _header(scope, b"cookie") or b""
    return any(
        part.strip().partition(b"=")[0] == SESSION_COOKIE
        for part in cookies.split(b";")
    )


def _authorization(scope: Scope) -> tuple[str, str]:
    """Scheme of the authorization header and the login of a Basic one:
    ("cookie", "-") with the session cookie only, ("none", "-") without
    either"""
    value = _header(scope, b"authorization")
    if value is None:
        return ("cookie" if _has_session_cookie(scope) else "none"), "-"
    scheme, _, credentials = value.partition(b" ")
    name = scheme.decode("ascii").lower() if _SCHEME.fullmatch(scheme) else "other"
    if name != "basic":
        return name, "-"
    try:
        decoded = base64.b64decode(credentials, validate=True).decode()
    except (binascii.Error, UnicodeDecodeError):
        return name, "-"
    login = decoded.partition(":")[0]
    return name, _escape(login, quoted=False) if login else "-"


def _user_agent(scope: Scope) -> str:
    value = _header(scope, b"user-agent")
    if not value:
        return "-"
    return '"' + _escape(value.decode("latin-1")[:USER_AGENT_MAX], quoted=True) + '"'


def _client(scope: Scope) -> str:
    client = scope.get("client")
    return f"{client[0]}:{client[1]}" if client else "-"


class AccessLogMiddleware:
    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        started = time.monotonic()
        status_code = 500

        async def send_wrapper(message: Message) -> None:
            nonlocal status_code
            if message["type"] == "http.response.start":
                status_code = message["status"]
            await send(message)

        try:
            await self.app(scope, receive, send_wrapper)
        finally:
            path = scope.get("path", "")
            query = scope.get("query_string", b"").decode("latin-1")
            target = f"{path}?{query}" if query else path
            scheme, login = _authorization(scope)
            logger.info(
                '%s "%s %s" %d %.0fms %s %s %s',
                _client(scope),
                scope.get("method", ""),
                target,
                status_code,
                (time.monotonic() - started) * 1000,
                login,
                scheme,
                _user_agent(scope),
            )
