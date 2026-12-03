# SPDX-FileCopyrightText: 2026 Inria
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Coverage tests for monitoring (profiles) router error branches."""

from unittest.mock import MagicMock

import pytest
from fastapi.testclient import TestClient

from app.core.deps import get_profiles_service
from app.core.security import get_current_user
from app.main import app
from app.schemas.user import User

_USER = User(login="alice", email="a@b.com", status="active")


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


class TestGetProfile:
    def test_500_on_exception(self, as_user):
        svc = MagicMock()
        svc.get_profile.side_effect = RuntimeError("io error")
        app.dependency_overrides[get_profiles_service] = lambda: svc
        r = as_user.get("/monitoring/myprofile")
        assert r.status_code == 500


class TestGetProfiles:
    def test_500_on_exception(self, as_user):
        svc = MagicMock()
        svc.get_profiles.side_effect = RuntimeError("io error")
        app.dependency_overrides[get_profiles_service] = lambda: svc
        r = as_user.get("/monitoring")
        assert r.status_code == 500


class TestSaveProfile:
    def test_400_on_value_error(self, as_user):
        svc = MagicMock()
        svc.save_profile.side_effect = ValueError("already exist")
        app.dependency_overrides[get_profiles_service] = lambda: svc
        r = as_user.post(
            "/monitoring",
            json={
                "profilename": "dup",
                "nodearch": "m3",
                "consumption": {
                    "current": True,
                    "voltage": True,
                    "power": True,
                    "period": 8244,
                    "average": 1,
                },
            },
        )
        assert r.status_code == 400

    def test_500_on_exception(self, as_user):
        svc = MagicMock()
        svc.save_profile.side_effect = RuntimeError("io error")
        app.dependency_overrides[get_profiles_service] = lambda: svc
        r = as_user.post(
            "/monitoring",
            json={
                "profilename": "p",
                "nodearch": "m3",
                "consumption": {
                    "current": True,
                    "voltage": True,
                    "power": True,
                    "period": 8244,
                    "average": 1,
                },
            },
        )
        assert r.status_code == 500


class TestModifyProfile:
    def test_400_on_value_error(self, as_user):
        svc = MagicMock()
        svc.modify_profile.side_effect = ValueError("conflict")
        app.dependency_overrides[get_profiles_service] = lambda: svc
        r = as_user.put(
            "/monitoring/old",
            json={
                "profilename": "new",
                "nodearch": "m3",
                "consumption": {
                    "current": True,
                    "voltage": True,
                    "power": True,
                    "period": 8244,
                    "average": 1,
                },
            },
        )
        assert r.status_code == 400

    def test_404_on_not_found(self, as_user):
        svc = MagicMock()
        svc.modify_profile.side_effect = FileNotFoundError("not found")
        app.dependency_overrides[get_profiles_service] = lambda: svc
        r = as_user.put(
            "/monitoring/missing",
            json={
                "profilename": "missing",
                "nodearch": "m3",
                "consumption": {
                    "current": True,
                    "voltage": True,
                    "power": True,
                    "period": 8244,
                    "average": 1,
                },
            },
        )
        assert r.status_code == 404

    def test_500_on_exception(self, as_user):
        svc = MagicMock()
        svc.modify_profile.side_effect = RuntimeError("io error")
        app.dependency_overrides[get_profiles_service] = lambda: svc
        r = as_user.put(
            "/monitoring/p",
            json={
                "profilename": "p",
                "nodearch": "m3",
                "consumption": {
                    "current": True,
                    "voltage": True,
                    "power": True,
                    "period": 8244,
                    "average": 1,
                },
            },
        )
        assert r.status_code == 500


class TestDeleteProfile:
    def test_500_on_exception(self, as_user):
        svc = MagicMock()
        svc.delete_profile.side_effect = RuntimeError("io error")
        app.dependency_overrides[get_profiles_service] = lambda: svc
        r = as_user.delete("/monitoring/myprofile")
        assert r.status_code == 500
