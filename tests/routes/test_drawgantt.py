# SPDX-FileCopyrightText: 2026 Inria
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Coverage tests for drawgantt router error branches and timestamp parsing."""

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


class TestParseDt:
    """_parse_dt: ISO string and Unix timestamp fallback."""

    def test_iso_string(self, client):
        svc = AsyncMock()
        svc.get_experiments_drawgantt.return_value = []
        app.dependency_overrides[get_experiments_service] = lambda: svc
        r = client.get(
            "/drawgantt/experiments?start=2024-01-01T00:00:00&stop=2024-01-02T00:00:00"
        )
        assert r.status_code == 200

    def test_unix_timestamp_fallback_experiments(self, client):
        svc = AsyncMock()
        svc.get_experiments_drawgantt.return_value = []
        app.dependency_overrides[get_experiments_service] = lambda: svc
        r = client.get("/drawgantt/experiments?start=1704067200.0&stop=1704153600.0")
        assert r.status_code == 200

    def test_unix_timestamp_fallback_nodes(self, client):
        svc = AsyncMock()
        svc.get_nodes_drawgantt.return_value = []
        app.dependency_overrides[get_experiments_service] = lambda: svc
        r = client.get("/drawgantt/nodes?start=1704067200.0&stop=1704153600.0")
        assert r.status_code == 200


class TestDrawganttErrors:
    """500 error handler branches."""

    def test_get_drawgantt_experiments_500(self, client):
        svc = AsyncMock()
        svc.get_experiments_drawgantt.side_effect = RuntimeError("db error")
        app.dependency_overrides[get_experiments_service] = lambda: svc
        r = client.get(
            "/drawgantt/experiments?start=2024-01-01T00:00:00&stop=2024-01-02T00:00:00"
        )
        assert r.status_code == 500

    def test_get_drawgantt_nodes_500(self, client):
        svc = AsyncMock()
        svc.get_nodes_drawgantt.side_effect = RuntimeError("db error")
        app.dependency_overrides[get_experiments_service] = lambda: svc
        r = client.get(
            "/drawgantt/nodes?start=2024-01-01T00:00:00&stop=2024-01-02T00:00:00"
        )
        assert r.status_code == 500
