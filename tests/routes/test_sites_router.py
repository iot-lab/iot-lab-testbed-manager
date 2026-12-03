# SPDX-FileCopyrightText: 2026 Inria
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Coverage tests for sites router error branches."""

from unittest.mock import AsyncMock

import pytest
from fastapi.testclient import TestClient

from app.core.deps import get_experiments_service
from app.main import app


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
