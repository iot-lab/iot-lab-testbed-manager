import asyncio
from urllib.parse import urlencode

import httpx


class RestClientError(Exception):
    """A REST call answered an unexpected status.

    The message names the method, URL, status and the start of the body so
    that a log line is enough to tell which backend refused what and why;
    ``body`` keeps the full response text (OAR puts its reason there).
    """

    def __init__(
        self,
        message: str,
        *,
        status_code: int | None = None,
        body: str | None = None,
    ) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.body = message if body is None else body


# Enough of an error body to see the reason without flooding the log
_BODY_EXCERPT = 300


def _check(r: httpx.Response, ok: tuple[int, ...]) -> str:
    if r.status_code in ok:
        return r.text
    body = r.text
    message = f"{r.request.method} {r.request.url} -> {r.status_code} {r.reason_phrase}"
    if body:
        excerpt = body[:_BODY_EXCERPT]
        if len(body) > _BODY_EXCERPT:
            excerpt += "..."
        message += f": {excerpt}"
    raise RestClientError(message, status_code=r.status_code, body=body)


# The OAR API needs well over httpx's default 5s to serve the full resources
# listing (resources/full.json) on a populated testbed; the Java client had
# no timeout at all. Keep a bound so a hung backend cannot pin a worker
# forever, but a generous one.
_TIMEOUT = httpx.Timeout(120.0, connect=10.0)

# Site managers start and stop experiments synchronously: their gateway
# thread pool waits up to 360s, plus the firewall and Linux distribution
# setup. OAR bounds the prologue/epilogue to 8 minutes, so wait as long as
# OAR would before giving up on a site.
SITE_MANAGER_TIMEOUT = httpx.Timeout(480.0, connect=10.0)

# Shared httpx client per event loop, reused across requests to avoid a new
# connection (and TLS handshake) for every call. Keyed by loop id so it is
# recreated when the loop changes (e.g. between tests).
_clients: dict[int, httpx.AsyncClient] = {}


# Idle connections are dropped before the servers' own keep-alive timeout
# (Apache of the OAR API: 5s, the httpx default too): otherwise a request can
# go out on a connection the server is closing at that moment and fail with
# "Server disconnected without sending a response" (seen under bursts of
# submissions, 2026-10-27 benchmarks).
_KEEPALIVE_EXPIRY = 2.0  # seconds


def _get_client() -> httpx.AsyncClient:
    loop_id = id(asyncio.get_running_loop())
    client = _clients.get(loop_id)
    if client is None or client.is_closed:
        client = httpx.AsyncClient(
            timeout=_TIMEOUT,
            limits=httpx.Limits(keepalive_expiry=_KEEPALIVE_EXPIRY),
        )
        _clients[loop_id] = client
    return client


async def close_clients() -> None:
    """Close every open shared client (called on application shutdown)."""
    clients = list(_clients.values())
    _clients.clear()
    for client in clients:
        await client.aclose()


class RestClient:
    def __init__(self, base_url: str, timeout: httpx.Timeout = _TIMEOUT):
        self._base = base_url.rstrip("/")
        self._timeout = timeout

    async def get(self, path: str, headers: dict | None = None) -> str:
        url = f"{self._base}/{path}"
        try:
            r = await _get_client().get(
                url, headers=headers or {}, timeout=self._timeout
            )
        except httpx.RemoteProtocolError:
            # The server closed a kept-alive connection as the request went
            # out: a GET is safe to send again, once, on a new connection
            r = await _get_client().get(
                url, headers=headers or {}, timeout=self._timeout
            )
        return _check(r, (200,))

    async def post(self, path: str, json_body: str, headers: dict | None = None) -> str:
        h = {"Content-Type": "application/json", **(headers or {})}
        r = await _get_client().post(
            f"{self._base}/{path}",
            content=json_body,
            headers=h,
            timeout=self._timeout,
        )
        return _check(r, (200, 201))

    async def put(self, path: str) -> str:
        r = await _get_client().put(f"{self._base}/{path}", timeout=self._timeout)
        return _check(r, (200, 202))

    async def delete(self, path: str, headers: dict | None = None) -> str:
        r = await _get_client().delete(
            f"{self._base}/{path}", headers=headers or {}, timeout=self._timeout
        )
        return _check(r, (200, 202))

    async def post_multipart(
        self,
        path: str,
        files: list[tuple[str, bytes, str]],
        params: dict | None = None,
    ) -> str:
        """POST multipart/form-data. files is [(name, content_bytes, mime_type)]."""
        httpx_files = [(name, (name, content, ctype)) for name, content, ctype in files]
        # The site manager dispatches on the query string embedded in `path`
        # (e.g. "nodes?update&binary=true"). httpx replaces the URL query with
        # `params` when given (an empty dict included), so append extra
        # parameters to the URL by hand instead.
        url = f"{self._base}/{path}"
        if params:
            url += ("&" if "?" in url else "?") + urlencode(params)
        r = await _get_client().post(url, files=httpx_files, timeout=self._timeout)
        return _check(r, (200,))
