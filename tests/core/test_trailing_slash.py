# SPDX-FileCopyrightText: 2026 Inria
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Tests for the trailing-slash middleware."""

from unittest.mock import AsyncMock

from fastapi.testclient import TestClient

from app.core.deps import get_experiment_service
from app.core.security import get_current_user, is_current_user_admin
from app.main import app
from app.schemas.user import User


class TestTrailingSlash:
    def teardown_method(self):
        app.dependency_overrides.clear()

    def test_slashed_experiment_path_served_directly(self):
        """The websocket service requests /experiments/{id}/ (no redirect)."""
        svc = AsyncMock()
        svc.get_experiment.return_value = {"id": 24, "nodes": ["m3-1.grenoble"]}
        app.dependency_overrides[get_current_user] = lambda: User(login="webportal")
        app.dependency_overrides[is_current_user_admin] = lambda: True
        app.dependency_overrides[get_experiment_service] = lambda: svc
        client = TestClient(app)
        r = client.get("/experiments/24/", follow_redirects=False)
        assert r.status_code == 200
        assert r.json()["nodes"] == ["m3-1.grenoble"]

    def test_health_with_slash(self):
        r = TestClient(app).get("/health/", follow_redirects=False)
        assert r.status_code == 200

    def test_root_unaffected(self):
        r = TestClient(app).get("/", follow_redirects=False)
        assert r.status_code == 404
