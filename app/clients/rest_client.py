import asyncio
from urllib.parse import urlencode

import httpx


class RestClientError(Exception):
    pass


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


def _get_client() -> httpx.AsyncClient:
    loop_id = id(asyncio.get_running_loop())
    client = _clients.get(loop_id)
    if client is None or client.is_closed:
        client = httpx.AsyncClient(timeout=_TIMEOUT)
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
        r = await _get_client().get(
            f"{self._base}/{path}", headers=headers or {}, timeout=self._timeout
        )
        if r.status_code != 200:
            raise RestClientError(f"{r.reason_phrase}: {path}")
        return r.text

    async def post(self, path: str, json_body: str, headers: dict | None = None) -> str:
        h = {"Content-Type": "application/json", **(headers or {})}
        r = await _get_client().post(
            f"{self._base}/{path}",
            content=json_body,
            headers=h,
            timeout=self._timeout,
        )
        if r.status_code not in (200, 201):
            raise RestClientError(r.text)
        return r.text

    async def put(self, path: str) -> str:
        r = await _get_client().put(f"{self._base}/{path}", timeout=self._timeout)
        if r.status_code not in (200, 202):
            raise RestClientError(f"{r.reason_phrase}: {path}")
        return r.text

    async def delete(self, path: str, headers: dict | None = None) -> str:
        r = await _get_client().delete(
            f"{self._base}/{path}", headers=headers or {}, timeout=self._timeout
        )
        if r.status_code not in (200, 202):
            raise RestClientError(f"{r.reason_phrase}: {path}")
        return r.text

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
        if r.status_code != 200:
            raise RestClientError(f"{r.reason_phrase}: {path}")
        return r.text
