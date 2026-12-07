# SPDX-FileCopyrightText: 2026 Inria
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Coverage tests for sites router error branches."""

from collections.abc import Iterator
from unittest.mock import AsyncMock

import httpx
import pytest
import respx
from fastapi.testclient import TestClient

from app.core.config import get_settings
from app.core.deps import get_experiments_service, get_site_images_service
from app.core.security import get_current_user
from app.main import app
from app.schemas.user import User
from app.services.site_images_service import SiteImagesService

_SITE_MANAGER = "http://grenoble.test/eh"
_IMAGES = {
    "a8": {
        "default": "yocto:walnascar",
        "yocto": ["walnascar", "dunfell"],
        "oci": True,
    },
    "rpi3": {
        "default": "yocto:dunfell",
        "yocto": ["dunfell", "walnascar"],
        "oci": False,
    },
    "jetson-nano": {"default": "oci", "yocto": [], "oci": True},
}


@pytest.fixture(autouse=True)
def clear_overrides():
    yield
    app.dependency_overrides.clear()


@pytest.fixture
def client():
    return TestClient(app, raise_server_exceptions=False)


class TestSitesErrors:
    def test_get_sites_500(self, client):
        svc = AsyncMock()
        svc.get_sites.side_effect = RuntimeError("oar down")
        app.dependency_overrides[get_experiments_service] = lambda: svc
        r = client.get("/sites")
        assert r.status_code == 500

    def test_get_sites_details_500(self, client):
        svc = AsyncMock()
        svc.get_sites_details.side_effect = RuntimeError("oar down")
        app.dependency_overrides[get_experiments_service] = lambda: svc
        r = client.get("/sites/details")
        assert r.status_code == 500


class _Clock:
    now = 1000.0

    def __call__(self) -> float:
        return self.now


@pytest.fixture
def clock() -> _Clock:
    return _Clock()


@pytest.fixture
def images_client(clock: _Clock) -> Iterator[TestClient]:
    settings = get_settings().model_copy(
        update={"sitemanager_urls": f"grenoble:{_SITE_MANAGER}"}
    )
    service = SiteImagesService(settings, clock=clock)
    app.dependency_overrides[get_current_user] = lambda: User(
        login="alice", status="active", scopes=frozenset({"read"})
    )
    app.dependency_overrides[get_site_images_service] = lambda: service
    yield TestClient(app, raise_server_exceptions=False)


class TestSiteYocto:
    def test_site_images_route(self, images_client, clock):
        with respx.mock:
            route = respx.get(f"{_SITE_MANAGER}/images").mock(
                return_value=httpx.Response(200, json=_IMAGES)
            )
            r = images_client.get("/sites/grenoble/yocto")
            clock.now += 299
            again = images_client.get("/sites/grenoble/yocto")
            clock.now += 2
            images_client.get("/sites/grenoble/yocto")
        assert r.status_code == 200
        assert r.json() == {
            "a8": {
                "distros": ["dunfell", "walnascar"],
                "default": "walnascar",
                "default_image": "yocto:walnascar",
            },
            "rpi3": {
                "distros": ["dunfell", "walnascar"],
                "default": "dunfell",
                "default_image": "yocto:dunfell",
            },
            "jetson-nano": {
                "distros": [],
                "default": None,
                "default_image": "oci",
            },
        }
        assert again.json() == r.json()
        # the second call served from the cache, the third after 300 s not
        assert route.call_count == 2

    def test_site_images_unreachable_503(self, images_client):
        with respx.mock:
            respx.get(f"{_SITE_MANAGER}/images").mock(
                side_effect=httpx.ConnectError("refused")
            )
            r = images_client.get("/sites/grenoble/yocto")
        assert r.status_code == 503
        assert r.json()["message"] == "images of site grenoble unavailable"

    def test_site_images_invalid_answer_503(self, images_client):
        with respx.mock:
            respx.get(f"{_SITE_MANAGER}/images").mock(
                return_value=httpx.Response(200, json={"a8": {"default": 1}})
            )
            r = images_client.get("/sites/grenoble/yocto")
        assert r.status_code == 503

    def test_site_images_error_cached_briefly(self, images_client, clock):
        """A failed read answered for 30 s without reading the site again"""
        with respx.mock:
            route = respx.get(f"{_SITE_MANAGER}/images").mock(
                side_effect=[
                    httpx.Response(500, text="boom"),
                    httpx.Response(200, json={}),
                ]
            )
            assert images_client.get("/sites/grenoble/yocto").status_code == 503
            clock.now += 29
            again = images_client.get("/sites/grenoble/yocto")
            assert route.call_count == 1
            clock.now += 2
            r = images_client.get("/sites/grenoble/yocto")
        assert again.status_code == 503
        assert again.json()["message"] == "images of site grenoble unavailable"
        assert route.call_count == 2
        assert r.status_code == 200
        assert r.json() == {}

    def test_unknown_site_404(self, images_client):
        assert images_client.get("/sites/nowhere/yocto").status_code == 404

    def test_needs_read_scope(self, images_client):
        app.dependency_overrides[get_current_user] = lambda: User(
            login="alice", status="active", scopes=frozenset({"experiments"})
        )
        assert images_client.get("/sites/grenoble/yocto").status_code == 403

    def test_needs_authentication(self):
        client = TestClient(app, raise_server_exceptions=False)
        assert client.get("/sites/grenoble/yocto").status_code == 401

    def test_site_images_stale(self, images_client, clock):
        with respx.mock:
            respx.get(f"{_SITE_MANAGER}/images").mock(
                side_effect=[
                    httpx.Response(200, json=_IMAGES),
                    httpx.ConnectError("refused"),
                ]
            )
            first = images_client.get("/sites/grenoble/yocto")
            clock.now += 301
            stale = images_client.get("/sites/grenoble/yocto")
        assert stale.status_code == 200
        assert stale.json() == first.json()
