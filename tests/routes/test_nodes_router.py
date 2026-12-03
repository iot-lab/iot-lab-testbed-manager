# SPDX-FileCopyrightText: 2026 Inria
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Coverage tests for nodes router error branches."""

from unittest.mock import AsyncMock

import pytest
from fastapi.testclient import TestClient

from app.core.deps import get_experiments_service, get_nodes_service
from app.core.security import get_admin_user, get_current_user
from app.main import app
from app.schemas.user import User

_USER = User(login="alice", email="a@b.com", status="active")
_ADMIN = User(login="admin", email="admin@b.com", status="active")


@pytest.fixture(autouse=True)
def clear_overrides():
    yield
    app.dependency_overrides.clear()


@pytest.fixture
def client():
    return TestClient(app, raise_server_exceptions=False)


@pytest.fixture
def as_user(client):
    app.dependency_overrides[get_current_user] = lambda: _USER
    return client


@pytest.fixture
def as_admin(client):
    app.dependency_overrides[get_current_user] = lambda: _ADMIN
    app.dependency_overrides[get_admin_user] = lambda: _ADMIN
    return client


class TestGetNodes:
    def test_default_state_is_all(self, as_user):
        svc = AsyncMock()
        svc.get_nodes.return_value = []
        app.dependency_overrides[get_experiments_service] = lambda: svc
        r = as_user.get("/nodes")
        assert r.status_code == 200
        # site, archi, state default to "all" (matching the original Java).
        assert svc.get_nodes.await_args.args[1:] == ("all", "all", "all")

    def test_403_on_permission_error(self, as_user):
        svc = AsyncMock()
        svc.get_nodes.side_effect = PermissionError("forbidden")
        app.dependency_overrides[get_experiments_service] = lambda: svc
        r = as_user.get("/nodes")
        assert r.status_code == 403

    def test_500_on_exception(self, as_user):
        svc = AsyncMock()
        svc.get_nodes.side_effect = RuntimeError("oar error")
        app.dependency_overrides[get_experiments_service] = lambda: svc
        r = as_user.get("/nodes")
        assert r.status_code == 500

    def test_400_on_value_error(self, as_user):
        svc = AsyncMock()
        svc.get_nodes.side_effect = ValueError("bad param")
        app.dependency_overrides[get_experiments_service] = lambda: svc
        r = as_user.get("/nodes")
        assert r.status_code == 400

    def test_404_on_not_found(self, as_user):
        svc = AsyncMock()
        svc.get_nodes.side_effect = FileNotFoundError("missing")
        app.dependency_overrides[get_experiments_service] = lambda: svc
        r = as_user.get("/nodes")
        assert r.status_code == 404


class TestGetNodesIds:
    def test_500_on_exception(self, as_user):
        svc = AsyncMock()
        svc.get_nodes_id.side_effect = RuntimeError("oar error")
        app.dependency_overrides[get_experiments_service] = lambda: svc
        r = as_user.get("/nodes/ids")
        assert r.status_code == 500


class TestUpdateNodesProperties:
    def test_500_on_exception(self, as_admin):
        svc = AsyncMock()
        svc.send_update_nodes_properties.side_effect = RuntimeError("failed")
        app.dependency_overrides[get_nodes_service] = lambda: svc
        r = as_admin.put("/nodes")
        assert r.status_code == 500
