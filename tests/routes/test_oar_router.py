"""Coverage tests for oar router error branches."""

from unittest.mock import AsyncMock

import pytest
from fastapi.testclient import TestClient

from app.core.deps import get_experiment_service
from app.main import app


@pytest.fixture(autouse=True)
def clear_overrides():
    yield
    app.dependency_overrides.clear()


@pytest.fixture
def client():
    return TestClient(app, raise_server_exceptions=False)


class TestOarPrologue:
    def test_prologue_500_on_exception(self, client):
        svc = AsyncMock()
        svc.start_experiment.side_effect = RuntimeError("node unreachable")
        app.dependency_overrides[get_experiment_service] = lambda: svc
        r = client.post("/oar/prologue", json={"id": 99})
        assert r.status_code == 500


class TestOarEpilogue:
    def test_epilogue_500_on_exception(self, client):
        svc = AsyncMock()
        svc.stop_experiment_sites.side_effect = RuntimeError("node unreachable")
        app.dependency_overrides[get_experiment_service] = lambda: svc
        r = client.post("/oar/epilogue", json={"id": 99})
        assert r.status_code == 500
