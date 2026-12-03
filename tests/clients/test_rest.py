# SPDX-FileCopyrightText: 2026 Inria
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Tests for RestClient."""

import pytest

from app.clients.rest_client import (
    SITE_MANAGER_TIMEOUT,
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
    async def test_post_multipart_keeps_path_query_string(self):
        import httpx
        import respx

        with respx.mock:
            route = respx.post("http://site/eh/nodes").mock(
                return_value=httpx.Response(200, text="{}")
            )
            client = RestClient("http://site/eh")
            await client.post_multipart(
                "nodes?update&binary=true&offset=4096",
                [("firmware.bin", b"\x7fELF", "application/octet-stream")],
            )
            sent = route.calls[0].request.url
            assert sent.query == b"update&binary=true&offset=4096"

    @pytest.mark.anyio
    async def test_post_multipart_merges_extra_params_with_query(self):
        import httpx
        import respx

        with respx.mock:
            route = respx.post("http://site/eh/experiments/1/script/alice").mock(
                return_value=httpx.Response(200, text="{}")
            )
            client = RestClient("http://site/eh")
            await client.post_multipart(
                "experiments/1/script/alice?run",
                [("s.sh", b"#!/bin/sh", "application/octet-stream")],
                params={"x": "1"},
            )
            sent = route.calls[0].request.url
            assert sent.query == b"run&x=1"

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

    @pytest.mark.anyio
    async def test_site_manager_timeout_covers_oar_prologue_bound(self):
        assert SITE_MANAGER_TIMEOUT.read == 480.0
        assert SITE_MANAGER_TIMEOUT.connect == 10.0

    @pytest.mark.anyio
    async def test_client_timeout_is_applied_per_request(self):
        import httpx
        import respx

        with respx.mock:
            route = respx.get("http://site/eh/experiments/1/script").mock(
                return_value=httpx.Response(200, text="{}")
            )
            client = RestClient("http://site/eh", timeout=SITE_MANAGER_TIMEOUT)
            await client.get("experiments/1/script?status")
            sent = route.calls[0].request
            assert sent.extensions["timeout"]["read"] == 480.0


class TestRestClientErrorMessage:
    @pytest.mark.anyio
    async def test_message_names_method_url_status_and_body(self):
        import httpx
        import respx

        with respx.mock:
            respx.get("http://oar/api/jobs/1.json").mock(
                return_value=httpx.Response(503, text="OAR database down")
            )
            with pytest.raises(RestClientError) as info:
                await RestClient("http://oar/api").get("jobs/1.json")
        message = str(info.value)
        assert "GET http://oar/api/jobs/1.json" in message
        assert "503 Service Unavailable" in message
        assert "OAR database down" in message
        assert info.value.status_code == 503

    @pytest.mark.anyio
    async def test_long_body_is_truncated_in_message_but_kept(self):
        import httpx
        import respx

        body = "x" * 1000
        with respx.mock:
            respx.post("http://oar/api/jobs").mock(
                return_value=httpx.Response(400, text=body)
            )
            with pytest.raises(RestClientError) as info:
                await RestClient("http://oar/api").post("jobs", "{}")
        assert str(info.value).endswith("...")
        assert len(str(info.value)) < 500
        assert info.value.body == body

    def test_plain_message_is_the_body(self):
        assert RestClientError("quota exceeded").body == "quota exceeded"


class TestKeepAlive:
    @pytest.mark.anyio
    async def test_idle_connections_dropped_before_apache_closes_them(self):
        pool = _get_client()._transport._pool
        # Apache's KeepAliveTimeout is 5s
        assert pool._keepalive_expiry < 5.0

    @pytest.mark.anyio
    async def test_get_sent_again_when_the_server_drops_the_connection(self):
        import httpx
        import respx

        with respx.mock:
            route = respx.get("http://oar/api/resources").mock(
                side_effect=[
                    httpx.RemoteProtocolError(
                        "Server disconnected without sending a response."
                    ),
                    httpx.Response(200, text='{"items":[]}'),
                ]
            )
            result = await RestClient("http://oar/api").get("resources")
        assert result == '{"items":[]}'
        assert route.call_count == 2

    @pytest.mark.anyio
    async def test_post_not_sent_again(self):
        import httpx
        import respx

        with respx.mock:
            route = respx.post("http://oar/api/jobs").mock(
                side_effect=httpx.RemoteProtocolError("dropped")
            )
            with pytest.raises(httpx.RemoteProtocolError):
                await RestClient("http://oar/api").post("jobs", "{}")
        assert route.call_count == 1


class TestMaxRequests:
    @pytest.mark.anyio
    async def test_requests_in_flight_bounded(self):
        import asyncio

        import httpx
        import respx

        in_flight = 0
        highest = 0

        async def answer(request):
            nonlocal in_flight, highest
            in_flight += 1
            highest = max(highest, in_flight)
            await asyncio.sleep(0.01)
            in_flight -= 1
            return httpx.Response(200, text="{}")

        client = RestClient("http://oar/api", max_requests=3)
        with respx.mock:
            respx.get("http://oar/api/jobs").mock(side_effect=answer)
            await asyncio.gather(*(client.get("jobs") for _ in range(10)))
        assert highest == 3

    @pytest.mark.anyio
    async def test_no_bound_by_default(self):
        import asyncio

        import httpx
        import respx

        in_flight = 0
        highest = 0

        async def answer(request):
            nonlocal in_flight, highest
            in_flight += 1
            highest = max(highest, in_flight)
            await asyncio.sleep(0.01)
            in_flight -= 1
            return httpx.Response(200, text="{}")

        with respx.mock:
            respx.get("http://oar/api/jobs").mock(side_effect=answer)
            await asyncio.gather(
                *(RestClient("http://oar/api").get("jobs") for _ in range(10))
            )
        assert highest == 10
