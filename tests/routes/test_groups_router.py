# SPDX-FileCopyrightText: 2026 Inria
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Coverage tests for groups router error branches."""

from unittest.mock import MagicMock

import pytest
from fastapi.testclient import TestClient

from app.core.deps import get_users_service
from app.core.security import get_admin_user, get_current_user
from app.main import app
from app.schemas.user import User

_ADMIN = User(login="admin", email="admin@b.com", status="active")
_USER = User(login="alice", email="a@b.com", status="active")


@pytest.fixture(autouse=True)
def clear_overrides():
    yield
    app.dependency_overrides.clear()


@pytest.fixture
def client():
    return TestClient(app, raise_server_exceptions=False)


@pytest.fixture
def as_admin(client):
    app.dependency_overrides[get_current_user] = lambda: _ADMIN
    app.dependency_overrides[get_admin_user] = lambda: _ADMIN
    return client


class TestGetGroups:
    def test_500_on_exception(self, as_admin):
        svc = MagicMock()
        svc.get_groups.side_effect = RuntimeError("ldap down")
        app.dependency_overrides[get_users_service] = lambda: svc
        r = as_admin.get("/groups")
        assert r.status_code == 500

    def test_400_on_value_error(self, as_admin):
        svc = MagicMock()
        svc.get_groups.side_effect = ValueError("bad param")
        app.dependency_overrides[get_users_service] = lambda: svc
        r = as_admin.get("/groups")
        assert r.status_code == 400


class TestCreateGroup:
    def test_400_on_value_error(self, as_admin):
        svc = MagicMock()
        svc.create_group.side_effect = ValueError("group exists")
        app.dependency_overrides[get_users_service] = lambda: svc
        r = as_admin.post("/groups", json={"name": "existing"})
        assert r.status_code == 400

    def test_500_on_exception(self, as_admin):
        svc = MagicMock()
        svc.create_group.side_effect = RuntimeError("ldap error")
        app.dependency_overrides[get_users_service] = lambda: svc
        r = as_admin.post("/groups", json={"name": "newgroup"})
        assert r.status_code == 500


class TestDeleteGroup:
    def test_404_on_not_found(self, as_admin):
        svc = MagicMock()
        svc.delete_group.side_effect = FileNotFoundError("not found")
        app.dependency_overrides[get_users_service] = lambda: svc
        r = as_admin.delete("/groups/missing")
        assert r.status_code == 404

    def test_500_on_exception(self, as_admin):
        svc = MagicMock()
        svc.delete_group.side_effect = RuntimeError("ldap error")
        app.dependency_overrides[get_users_service] = lambda: svc
        r = as_admin.delete("/groups/mygroup")
        assert r.status_code == 500
