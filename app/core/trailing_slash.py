# SPDX-FileCopyrightText: 2026 Inria
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Serve "/path/" as "/path" without a redirect.

Starlette answers a 307 to the un-slashed path when a route only exists
without the trailing slash. The Location header is built from the Host
header, which Apache rewrites to the backend name (testbed-manager:8081),
so clients following the redirect end up on a name they cannot resolve; the
websocket service does exactly that with GET /experiments/{id}/. The Java
service matched slashed paths directly, so do the same by rewriting the
request path before routing.
"""

from starlette.types import ASGIApp, Receive, Scope, Send


class StripTrailingSlashMiddleware:
    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] in ("http", "websocket"):
            path = scope.get("path", "")
            if len(path) > 1 and path.endswith("/"):
                scope["path"] = path.rstrip("/")
                raw_path = scope.get("raw_path")
                if isinstance(raw_path, bytes) and raw_path.endswith(b"/"):
                    scope["raw_path"] = raw_path.rstrip(b"/")
        await self.app(scope, receive, send)
