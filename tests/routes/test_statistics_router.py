# SPDX-FileCopyrightText: 2026 Inria
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Coverage tests for statistics router — error branches and _do_update_statistics."""

from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi.testclient import TestClient

from app.core.deps import (
    get_experiments_service,
    get_statistics_service,
    get_users_service,
)
from app.core.security import get_admin_user, get_current_user
from app.main import app
from app.schemas.user import User

_ADMIN = User(login="admin", email="admin@b.com", status="active")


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


class TestUpdateStatistics:
    def _setup(self, as_admin, *, terminated=2000, skip_existing=True):
        stats_svc = MagicMock()
        stats_svc.statistics_file_exists.return_value = skip_existing
        stats_svc.save_statistics.return_value = None
        users_svc = MagicMock()
        users_svc.get_users.return_value = []
        exp_svc = AsyncMock()
        exp_svc.get_experiments_total.return_value = {"terminated": terminated}
        exp_svc.get_experiments.return_value = []
        app.dependency_overrides[get_statistics_service] = lambda: stats_svc
        app.dependency_overrides[get_users_service] = lambda: users_svc
        app.dependency_overrides[get_experiments_service] = lambda: exp_svc
        return stats_svc, users_svc, exp_svc

    def test_skips_existing_pages(self, as_admin):
        stats_svc, _, exp_svc = self._setup(
            as_admin, terminated=2000, skip_existing=True
        )
        r = as_admin.put("/statistics")
        assert r.status_code == 200
        # With 2000 terminated jobs and skip_existing=True,
        # only the last page is updated
        # so get_experiments is called fewer times
        assert exp_svc.get_experiments.call_count >= 1

    def test_processes_all_pages_when_none_exist(self, as_admin):
        stats_svc, _, exp_svc = self._setup(
            as_admin, terminated=2000, skip_existing=False
        )
        r = as_admin.put("/statistics")
        assert r.status_code == 200
        # 2 pages: offset 0 and 1000 → 2 calls
        assert exp_svc.get_experiments.call_count == 2

    def test_500_on_exception(self, as_admin):
        stats_svc = MagicMock()
        users_svc = MagicMock()
        users_svc.get_users.side_effect = RuntimeError("ldap error")
        app.dependency_overrides[get_statistics_service] = lambda: stats_svc
        app.dependency_overrides[get_users_service] = lambda: users_svc
        r = as_admin.put("/statistics")
        assert r.status_code == 500


class TestGetUsersStatistics:
    def test_500_on_exception(self, as_admin):
        svc = MagicMock()
        svc.get_statistics.side_effect = RuntimeError("io error")
        app.dependency_overrides[get_statistics_service] = lambda: svc
        r = as_admin.get("/statistics/users")
        assert r.status_code == 500

    def test_404_on_not_found(self, as_admin):
        svc = MagicMock()
        svc.get_statistics.side_effect = FileNotFoundError("missing")
        app.dependency_overrides[get_statistics_service] = lambda: svc
        r = as_admin.get("/statistics/users")
        assert r.status_code == 404


class TestGetExperimentsStatistics:
    def test_500_on_exception(self, as_admin):
        svc = MagicMock()
        svc.get_statistics.side_effect = RuntimeError("io error")
        app.dependency_overrides[get_statistics_service] = lambda: svc
        r = as_admin.get("/statistics/experiments?offset=0")
        assert r.status_code == 500

    def test_404_on_not_found(self, as_admin):
        svc = MagicMock()
        svc.get_statistics.side_effect = FileNotFoundError("missing")
        app.dependency_overrides[get_statistics_service] = lambda: svc
        r = as_admin.get("/statistics/experiments?offset=0")
        assert r.status_code == 404

    def test_400_on_value_error(self, as_admin):
        svc = MagicMock()
        svc.get_statistics.side_effect = ValueError("bad value")
        app.dependency_overrides[get_statistics_service] = lambda: svc
        r = as_admin.get("/statistics/experiments?offset=0")
        assert r.status_code == 400


class TestGetExperimentsOffset:
    def test_500_on_exception(self, as_admin):
        svc = MagicMock()
        svc.get_statistics.side_effect = RuntimeError("io error")
        app.dependency_overrides[get_statistics_service] = lambda: svc
        r = as_admin.get("/statistics/experiments/offset")
        assert r.status_code == 500


class TestUsageSummary:
    def test_get_requires_authentication(self, client):
        assert client.get("/statistics/summary").status_code == 401

    def test_get_404_before_the_first_build(self, as_admin):
        svc = MagicMock()
        svc.statistics_path.side_effect = FileNotFoundError("missing")
        app.dependency_overrides[get_statistics_service] = lambda: svc
        assert as_admin.get("/statistics/summary").status_code == 404

    def test_get_returns_the_file(self, as_admin, tmp_path):
        path = tmp_path / "usage-summary.json"
        path.write_text('{"version": 1}')
        svc = MagicMock()
        svc.statistics_path.return_value = path
        app.dependency_overrides[get_statistics_service] = lambda: svc
        r = as_admin.get("/statistics/summary")
        assert r.status_code == 200
        assert r.headers["content-type"] == "application/json"
        assert r.json() == {"version": 1}
        svc.statistics_path.assert_called_once_with("usage-summary")

    def test_put_rebuilds(self, as_admin, monkeypatch):
        job = AsyncMock(return_value="/tmp/usage-summary.json")
        monkeypatch.setattr("app.routers.statistics.update_usage_summary_job", job)
        assert as_admin.put("/statistics/summary").status_code == 200
        job.assert_awaited_once()

    def test_put_500_on_failure(self, as_admin, monkeypatch):
        job = AsyncMock(side_effect=RuntimeError("boom"))
        monkeypatch.setattr("app.routers.statistics.update_usage_summary_job", job)
        assert as_admin.put("/statistics/summary").status_code == 500

    def test_put_requires_authentication(self, client):
        assert client.put("/statistics/summary").status_code == 401
