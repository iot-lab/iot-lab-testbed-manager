import httpx


class RestClientError(Exception):
    pass


class RestClient:
    def __init__(self, base_url: str):
        self._base = base_url.rstrip("/")

    async def get(self, path: str, headers: dict | None = None) -> str:
        async with httpx.AsyncClient() as client:
            r = await client.get(f"{self._base}/{path}", headers=headers or {})
        if r.status_code != 200:
            raise RestClientError(f"{r.reason_phrase}: {path}")
        return r.text

    async def post(self, path: str, json_body: str, headers: dict | None = None) -> str:
        h = {"Content-Type": "application/json", **(headers or {})}
        async with httpx.AsyncClient() as client:
            r = await client.post(f"{self._base}/{path}", content=json_body, headers=h)
        if r.status_code not in (200, 201):
            raise RestClientError(r.text)
        return r.text

    async def put(self, path: str) -> str:
        async with httpx.AsyncClient() as client:
            r = await client.put(f"{self._base}/{path}")
        if r.status_code not in (200, 202):
            raise RestClientError(f"{r.reason_phrase}: {path}")
        return r.text

    async def delete(self, path: str, headers: dict | None = None) -> str:
        async with httpx.AsyncClient() as client:
            r = await client.delete(f"{self._base}/{path}", headers=headers or {})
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
        async with httpx.AsyncClient() as client:
            r = await client.post(
                f"{self._base}/{path}",
                files=httpx_files,
                params=params or {},
            )
        if r.status_code != 200:
            raise RestClientError(f"{r.reason_phrase}: {path}")
        return r.text
