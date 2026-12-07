# SPDX-FileCopyrightText: 2026 Inria
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Coverage tests for oar router error branches."""

import asyncio
import logging
from unittest.mock import AsyncMock, MagicMock

import ldap3
import pytest
from fastapi.testclient import TestClient

from app.clients.ldap_client import LdapException, LdapUnavailableError
from app.core.deps import get_experiment_service, get_ldap_client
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
def ldap_client():
    ldap = MagicMock()
    ldap.get_user.return_value = User(login="alice", status="active")
    return ldap


@pytest.fixture
def client(ldap_client, monkeypatch):
    monkeypatch.setattr(oar, "INACTIVE_OWNER_DELETE_DELAY", 0)
    app.dependency_overrides[get_admin_user] = lambda: _ADMIN
    app.dependency_overrides[get_ldap_client] = lambda: ldap_client
    return TestClient(app, raise_server_exceptions=False)


def _service() -> AsyncMock:
    svc = AsyncMock()
    svc.get_owner.return_value = "alice"
    svc.delete_job.return_value = True
    svc.refuse_start = MagicMock()
    return svc


class TestPrologueOwnerCheck:
    def test_active_owner_started(self, client, ldap_client):
        svc = _service()
        app.dependency_overrides[get_experiment_service] = lambda: svc
        r = client.post("/oar/prologue", json={"jobid": 99})
        assert r.status_code == 200
        ldap_client.get_user.assert_called_once_with("alice")
        svc.start_experiment.assert_awaited_once_with(99)
        svc.delete_job.assert_not_awaited()

    @pytest.mark.parametrize(
        ("lookup", "state"),
        [
            ({"return_value": User(login="alice", status="inactive")}, "inactive"),
            ({"side_effect": LdapException("User alice not found")}, "missing"),
        ],
    )
    def test_inactive_owner_job_deleted(
        self, client, ldap_client, caplog, lookup, state
    ):
        ldap_client.get_user.configure_mock(**lookup)
        svc = _service()
        app.dependency_overrides[get_experiment_service] = lambda: svc
        with caplog.at_level(logging.WARNING, logger="app.routers.oar"):
            r = client.post("/oar/prologue", json={"jobid": 99})
        assert r.status_code == 200
        svc.start_experiment.assert_not_awaited()
        svc.refuse_start.assert_called_once_with(
            99, "alice", f"owner {state} at the start"
        )
        svc.delete_job.assert_awaited_once_with(
            99, "alice", f"owner {state} at the start"
        )
        assert f"Experiment 99 of alice not started, account {state}" in caplog.text

    def test_job_deleted_after_the_answer(self, client, ldap_client, monkeypatch):
        """The deletion waits for the prologue to end (job Running)"""
        ldap_client.get_user.return_value = User(login="alice", status="inactive")
        svc = _service()
        app.dependency_overrides[get_experiment_service] = lambda: svc
        delays: list[float] = []
        sleep = asyncio.sleep

        async def recorded(delay):
            delays.append(delay)
            assert not svc.delete_job.await_count
            await sleep(0)

        monkeypatch.setattr(oar, "INACTIVE_OWNER_DELETE_DELAY", 7.0)
        monkeypatch.setattr(oar.asyncio, "sleep", recorded)
        r = client.post("/oar/prologue", json={"jobid": 99})
        assert r.status_code == 200
        assert delays == [7.0]
        svc.delete_job.assert_awaited_once()

    @pytest.mark.parametrize(
        "error",
        [
            LdapUnavailableError("timeout"),
            ldap3.core.exceptions.LDAPSocketOpenError("unreachable"),
            RuntimeError("unexpected"),
        ],
    )
    def test_ldap_down_started_as_before(self, client, ldap_client, caplog, error):
        ldap_client.get_user.side_effect = error
        svc = _service()
        app.dependency_overrides[get_experiment_service] = lambda: svc
        with caplog.at_level(logging.WARNING, logger="app.routers.oar"):
            r = client.post("/oar/prologue", json={"jobid": 99})
        assert r.status_code == 200
        svc.start_experiment.assert_awaited_once_with(99)
        svc.delete_job.assert_not_awaited()
        assert "Owner alice not checked" in caplog.text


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


class TestRefusedStartEpilogue:
    def test_epilogue_does_not_call_the_sites(
        self, client, ldap_client, tmp_path, monkeypatch
    ):
        from app.schemas.oar import JobDetails
        from app.services import experiment_service
        from app.services.experiment_service import ExperimentService

        ldap_client.get_user.return_value = User(login="alice", status="inactive")
        settings = MagicMock()
        settings.experiments_home_path = str(tmp_path)
        oar_client = AsyncMock()
        oar_client.get_job_details.return_value = JobDetails(
            id=99, user="alice", state="Running", nodes={"m3-1.grenoble.iot-lab.info"}
        )
        oar_client.stop_job.return_value = {"id": 99, "status": "Delete request"}
        svc = ExperimentService(oar_client, settings, site_images=MagicMock())
        app.dependency_overrides[get_experiment_service] = lambda: svc
        dispatch = AsyncMock()
        monkeypatch.setattr(experiment_service, "_dispatch_multipart", dispatch)
        monkeypatch.setattr(experiment_service, "_dispatch_delete", dispatch)

        assert client.post("/oar/prologue", json={"jobid": 99}).status_code == 200
        oar_client.stop_job.assert_awaited_once_with(99, "alice")
        r = client.post("/oar/epilogue", json={"jobid": 99})
        assert r.status_code == 200
        dispatch.assert_not_awaited()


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
