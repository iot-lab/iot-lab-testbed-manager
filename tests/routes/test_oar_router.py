# SPDX-FileCopyrightText: 2026 Inria
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Coverage tests for oar router error branches."""

import asyncio
from unittest.mock import AsyncMock

import pytest
from fastapi.testclient import TestClient

from app.core.deps import get_experiment_service
from app.core.security import get_admin_user
from app.main import app
from app.routers import oar
from app.schemas.user import User

_ADMIN = User(login="admin", status="active")


async def _slow(_exp_id):
    await asyncio.sleep(10)


@pytest.fixture(autouse=True)
def clear_overrides():
    yield
    app.dependency_overrides.clear()


@pytest.fixture
def client():
    app.dependency_overrides[get_admin_user] = lambda: _ADMIN
    return TestClient(app, raise_server_exceptions=False)


class TestOarPrologue:
    def test_prologue_500_on_exception(self, client):
        svc = AsyncMock()
        svc.start_experiment.side_effect = RuntimeError("node unreachable")
        app.dependency_overrides[get_experiment_service] = lambda: svc
        r = client.post("/oar/prologue", json={"jobid": 99})
        assert r.status_code == 500

    def test_prologue_500_after_the_deadline(self, client, monkeypatch):
        monkeypatch.setattr(oar, "SCRIPT_DEADLINE", 0.05)
        svc = AsyncMock()
        svc.start_experiment.side_effect = _slow
        app.dependency_overrides[get_experiment_service] = lambda: svc
        r = client.post("/oar/prologue", json={"jobid": 99})
        assert r.status_code == 500


class TestOarEpilogue:
    def test_epilogue_500_on_exception(self, client):
        svc = AsyncMock()
        svc.stop_experiment_sites.side_effect = RuntimeError("node unreachable")
        app.dependency_overrides[get_experiment_service] = lambda: svc
        r = client.post("/oar/epilogue", json={"jobid": 99})
        assert r.status_code == 500

    def test_epilogue_500_after_the_deadline(self, client, monkeypatch):
        monkeypatch.setattr(oar, "SCRIPT_DEADLINE", 0.05)
        svc = AsyncMock()
        svc.stop_experiment_sites.side_effect = _slow
        app.dependency_overrides[get_experiment_service] = lambda: svc
        r = client.post("/oar/epilogue", json={"jobid": 99})
        assert r.status_code == 500
