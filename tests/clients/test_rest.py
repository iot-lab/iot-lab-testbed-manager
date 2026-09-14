"""Tests for RestClient."""

import pytest

from app.clients.rest_client import (
    RestClient,
    RestClientError,
    _get_client,
    close_clients,
)


class TestSharedClient:
    @pytest.mark.anyio
    async def test_client_is_reused_within_loop(self):
        first = _get_client()
        second = _get_client()
        assert first is second

    @pytest.mark.anyio
    async def test_close_clients_recreates_on_next_use(self):
        first = _get_client()
        await close_clients()
        assert first.is_closed
        second = _get_client()
        assert second is not first
        assert not second.is_closed


class TestRestClient:
    @pytest.mark.anyio
    async def test_get_success(self):
        import httpx
        import respx

        with respx.mock:
            respx.get("http://oar/api/items").mock(
                return_value=httpx.Response(200, text='{"items":[]}')
            )
            client = RestClient("http://oar/api")
            result = await client.get("items")
            assert result == '{"items":[]}'

    @pytest.mark.anyio
    async def test_get_failure_raises(self):
        import httpx
        import respx

        with respx.mock:
            respx.get("http://oar/api/bad").mock(
                return_value=httpx.Response(404, text="Not Found")
            )
            client = RestClient("http://oar/api")
            with pytest.raises(RestClientError):
                await client.get("bad")

    @pytest.mark.anyio
    async def test_post_success(self):
        import httpx
        import respx

        with respx.mock:
            respx.post("http://oar/api/jobs").mock(
                return_value=httpx.Response(201, text='{"id":42}')
            )
            client = RestClient("http://oar/api")
            result = await client.post("jobs", '{"resource":"node"}')
            assert result == '{"id":42}'

    @pytest.mark.anyio
    async def test_post_failure_raises(self):
        import httpx
        import respx

        with respx.mock:
            respx.post("http://oar/api/jobs").mock(
                return_value=httpx.Response(500, text="error")
            )
            client = RestClient("http://oar/api")
            with pytest.raises(RestClientError):
                await client.post("jobs", "{}")

    @pytest.mark.anyio
    async def test_put_success(self):
        import httpx
        import respx

        with respx.mock:
            respx.put("http://oar/api/resources").mock(
                return_value=httpx.Response(202, text="ok")
            )
            client = RestClient("http://oar/api")
            result = await client.put("resources")
            assert result == "ok"

    @pytest.mark.anyio
    async def test_put_failure_raises(self):
        import httpx
        import respx

        with respx.mock:
            respx.put("http://oar/api/resources").mock(
                return_value=httpx.Response(500, text="err")
            )
            client = RestClient("http://oar/api")
            with pytest.raises(RestClientError):
                await client.put("resources")

    @pytest.mark.anyio
    async def test_delete_success(self):
        import httpx
        import respx

        with respx.mock:
            respx.delete("http://oar/api/jobs/1.json").mock(
                return_value=httpx.Response(200, text='{"id":1}')
            )
            client = RestClient("http://oar/api")
            result = await client.delete("jobs/1.json")
            assert '"id"' in result

    @pytest.mark.anyio
    async def test_delete_failure_raises(self):
        import httpx
        import respx

        with respx.mock:
            respx.delete("http://oar/api/jobs/99.json").mock(
                return_value=httpx.Response(404, text="not found")
            )
            client = RestClient("http://oar/api")
            with pytest.raises(RestClientError):
                await client.delete("jobs/99.json")

    @pytest.mark.anyio
    async def test_post_multipart_success(self):
        import httpx
        import respx

        with respx.mock:
            respx.post("http://oar/api/upload").mock(
                return_value=httpx.Response(200, text='{"ok":true}')
            )
            client = RestClient("http://oar/api")
            result = await client.post_multipart(
                "upload",
                [("file.bin", b"\x7fELF", "application/octet-stream")],
            )
            assert '"ok"' in result

    @pytest.mark.anyio
    async def test_post_multipart_failure_raises(self):
        import httpx
        import respx

        with respx.mock:
            respx.post("http://oar/api/upload").mock(
                return_value=httpx.Response(500, text="server error")
            )
            client = RestClient("http://oar/api")
            with pytest.raises(RestClientError):
                await client.post_multipart(
                    "upload",
                    [("file.bin", b"\x7fELF", "application/octet-stream")],
                )


class TestTimeout:
    @pytest.mark.anyio
    async def test_shared_client_uses_long_read_timeout(self):
        client = _get_client()
        assert client.timeout.read == 120.0
        assert client.timeout.connect == 10.0
