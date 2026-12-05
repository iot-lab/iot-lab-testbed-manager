# SPDX-FileCopyrightText: 2026 Inria
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Smoke tests for all routers — verifies routes are registered and auth is enforced."""

from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient

from app.core.config import Settings, get_settings
from app.core.deps import (
    get_destinations_service,
    get_experiment_service,
    get_experiments_service,
    get_firmware_service,
    get_ldap_client,
    get_nodes_service,
    get_profiles_service,
    get_statistics_service,
    get_users_service,
)
from app.core.security import get_admin_user, get_current_user, is_optional_admin
from app.main import app
from app.schemas.oar import JobDetails, Resource
from app.schemas.site import Sites
from app.schemas.user import User

_ADMIN = User(
    login="admin",
    firstName="Admin",
    lastName="User",
    email="admin@iot-lab.info",
    status="active",
)
_USER = User(
    login="testuser",
    firstName="Test",
    lastName="User",
    email="test@test.com",
    status="active",
)


@pytest.fixture(autouse=True)
def clear_overrides():
    yield
    app.dependency_overrides.clear()


@pytest.fixture
def client() -> TestClient:
    return TestClient(app, raise_server_exceptions=False)


@pytest.fixture
def as_user(client):
    """Authenticate requests as a regular (non-admin) user."""
    app.dependency_overrides[get_current_user] = lambda: _USER
    app.dependency_overrides[get_admin_user] = lambda: (_ for _ in ()).throw(
        HTTPException(403, "Admin role required")
    )
    return client


@pytest.fixture
def as_admin(client):
    """Authenticate requests as admin."""
    app.dependency_overrides[get_current_user] = lambda: _ADMIN
    app.dependency_overrides[get_admin_user] = lambda: _ADMIN
    return client


@pytest.fixture
def as_proxy(client):
    """Authenticate requests as the streaming proxy (streaming admin token)."""
    app.dependency_overrides[get_settings] = lambda: Settings.model_construct(
        streaming_admin_token="proxy-token"
    )
    client.headers["Authorization"] = "Bearer proxy-token"
    return client


# ─── health ────────────────────────────────────────────────────────────────────


def test_health(client):
    r = client.get("/health")
    assert r.status_code == 200
    assert r.json() == {"status": "ok"}


# ─── experiments — public endpoint ────────────────────────────────────────────


def test_get_running_experiments_public(client):
    svc = AsyncMock()
    svc.get_running_experiments.return_value = []
    app.dependency_overrides[get_experiments_service] = lambda: svc
    r = client.get("/experiments/running")
    assert r.status_code == 200
    assert r.json() == {"items": []}


def test_get_running_experiments_limit_exceeded(client):
    svc = AsyncMock()
    app.dependency_overrides[get_experiments_service] = lambda: svc
    r = client.get("/experiments/running?limit=501")
    assert r.status_code == 400


# ─── experiments — authenticated endpoints ────────────────────────────────────


def test_get_experiments_no_auth(client):
    r = client.get("/experiments")
    assert r.status_code == 401


def test_get_experiments(as_user):
    svc = AsyncMock()
    svc.get_user_experiments.return_value = [
        JobDetails(id=1, state="Running", user="testuser")
    ]
    app.dependency_overrides[get_experiments_service] = lambda: svc
    r = as_user.get("/experiments")
    assert r.status_code == 200
    data = r.json()
    assert "items" in data
    assert data["items"][0]["id"] == 1


def test_get_experiment_by_id(as_user):
    svc = AsyncMock()
    svc.get_experiment.return_value = {"id": 42, "state": "Running", "user": "testuser"}
    app.dependency_overrides[get_experiment_service] = lambda: svc
    r = as_user.get("/experiments/42")
    assert r.status_code == 200
    assert r.json()["id"] == 42


def test_stop_experiment(as_user):
    svc = AsyncMock()
    svc.stop_experiment.return_value = {"id": 42}
    app.dependency_overrides[get_experiment_service] = lambda: svc
    r = as_user.delete("/experiments/42")
    assert r.status_code == 200


def test_get_experiment_nodes(as_user):
    svc = AsyncMock()
    svc.get_experiment_nodes.return_value = [
        {"network_address": "m3-1.grenoble.iot-lab.info"}
    ]
    app.dependency_overrides[get_experiment_service] = lambda: svc
    r = as_user.get("/experiments/42/nodes")
    assert r.status_code == 200
    assert "items" in r.json()


# ─── experiments — admin-only ─────────────────────────────────────────────────


def test_get_all_experiments_user_gets_403(as_user):
    r = as_user.get("/experiments/all")
    assert r.status_code == 403


def test_get_all_experiments_admin(as_admin):
    svc = AsyncMock()
    svc.get_experiments.return_value = []
    app.dependency_overrides[get_experiments_service] = lambda: svc
    r = as_admin.get("/experiments/all")
    assert r.status_code == 200


def test_get_user_experiments_admin(as_admin):
    svc = AsyncMock()
    svc.get_user_experiments.return_value = []
    app.dependency_overrides[get_experiments_service] = lambda: svc
    r = as_admin.get("/experiments/users/alice")
    assert r.status_code == 200


def test_get_experiments_total(as_user):
    svc = AsyncMock()
    svc.get_experiments_total_user.return_value = {"total": 5}
    app.dependency_overrides[get_experiments_service] = lambda: svc
    r = as_user.get("/experiments/total")
    assert r.status_code == 200


# ─── nodes ─────────────────────────────────────────────────────────────────────


def test_get_nodes_no_auth(client):
    r = client.get("/nodes")
    assert r.status_code == 401


def test_get_nodes(as_user):
    svc = AsyncMock()
    svc.get_nodes.return_value = [
        Resource(
            network_address="m3-1.grenoble.iot-lab.info",
            state="Alive",
            archi="m3:at86rf231",
            site="grenoble",
            uid="1",
        )
    ]
    app.dependency_overrides[get_experiments_service] = lambda: svc
    r = as_user.get("/nodes")
    assert r.status_code == 200
    assert len(r.json()["items"]) == 1


def test_get_nodes_ids(as_user):
    from app.schemas.nodes import NodesSites

    svc = AsyncMock()
    svc.get_nodes_id.return_value = NodesSites(items=[])
    app.dependency_overrides[get_experiments_service] = lambda: svc
    r = as_user.get("/nodes/ids")
    assert r.status_code == 200


def test_update_nodes_admin_only(as_user):
    r = as_user.put("/nodes")
    assert r.status_code == 403


def test_update_nodes(as_admin):
    svc = AsyncMock()
    svc.send_update_nodes_properties.return_value = None
    app.dependency_overrides[get_nodes_service] = lambda: svc
    r = as_admin.put("/nodes")
    assert r.status_code == 200


# ─── firmwares ─────────────────────────────────────────────────────────────────


def test_get_firmwares_no_auth(client):
    r = client.get("/firmwares")
    assert r.status_code == 401


def test_get_firmwares(as_user):
    svc = MagicMock()
    svc.get_firmwares.return_value = []
    app.dependency_overrides[get_firmware_service] = lambda: svc
    r = as_user.get("/firmwares")
    assert r.status_code == 200
    assert r.json() == []


def test_delete_firmware(as_user):
    svc = MagicMock()
    svc.delete_user_firmware.return_value = None
    app.dependency_overrides[get_firmware_service] = lambda: svc
    r = as_user.delete("/firmwares/test.elf")
    assert r.status_code == 200


def test_delete_firmware_not_found(as_user):
    svc = MagicMock()
    svc.delete_user_firmware.side_effect = FileNotFoundError("not found")
    app.dependency_overrides[get_firmware_service] = lambda: svc
    r = as_user.delete("/firmwares/missing.elf")
    assert r.status_code == 404


# ─── monitoring (profiles) ─────────────────────────────────────────────────────


def test_get_profiles_no_auth(client):
    r = client.get("/monitoring")
    assert r.status_code == 401


def test_get_profiles(as_user):
    svc = MagicMock()
    svc.get_profiles.return_value = []
    app.dependency_overrides[get_profiles_service] = lambda: svc
    r = as_user.get("/monitoring")
    assert r.status_code == 200
    assert r.json() == []


def test_delete_profile_not_found(as_user):
    svc = MagicMock()
    svc.delete_profile.side_effect = FileNotFoundError("not found")
    app.dependency_overrides[get_profiles_service] = lambda: svc
    r = as_user.delete("/monitoring/myprofile")
    assert r.status_code == 404


# ─── users (admin) ─────────────────────────────────────────────────────────────


def test_get_users_no_auth(client):
    r = client.get("/users")
    assert r.status_code == 401


def test_get_users_user_gets_403(as_user):
    r = as_user.get("/users")
    assert r.status_code == 403


def test_get_users(as_admin):
    svc = MagicMock()
    svc.get_users.return_value = []
    app.dependency_overrides[get_users_service] = lambda: svc
    r = as_admin.get("/users")
    assert r.status_code == 200
    assert r.json() == []


def test_get_user_by_login(as_admin):
    svc = MagicMock()
    svc.get_user.return_value = _USER
    app.dependency_overrides[get_users_service] = lambda: svc
    r = as_admin.get("/users/testuser")
    assert r.status_code == 200
    assert r.json()["login"] == "testuser"


def test_activate_user(client):
    svc = AsyncMock()
    svc.activate_user.return_value = None
    app.dependency_overrides[get_users_service] = lambda: svc
    r = client.post("/users/activate", json={"hash": "a" * 64})
    assert r.status_code == 200


def test_activate_user_invalid_hash(client):
    svc = AsyncMock()
    app.dependency_overrides[get_users_service] = lambda: svc
    r = client.post("/users/activate", json={"hash": "not-a-valid-hash"})
    assert r.status_code == 400
    svc.activate_user.assert_not_called()


def test_activate_user_missing_hash(client):
    r = client.post("/users/activate", json={})
    assert r.status_code == 400


def test_send_users_email_user_gets_403(as_user):
    r = as_user.post(
        "/users/email",
        json={"recipients": ["alice@example.com"], "subject": "Hi", "body": "Hello"},
    )
    assert r.status_code == 403


def test_send_users_email(as_admin):
    svc = AsyncMock()
    svc.send_users_email.return_value = None
    app.dependency_overrides[get_users_service] = lambda: svc
    r = as_admin.post(
        "/users/email",
        json={"recipients": ["alice@example.com"], "subject": "Hi", "body": "Hello"},
    )
    assert r.status_code == 200
    svc.send_users_email.assert_called_once_with(["alice@example.com"], "Hi", "Hello")


# ─── user (self) ───────────────────────────────────────────────────────────────


def test_get_user_self_no_auth(client):
    r = client.get("/user")
    assert r.status_code == 401


def test_get_user_self(as_user):
    svc = MagicMock()
    svc.get_user.return_value = _USER
    app.dependency_overrides[get_users_service] = lambda: svc
    r = as_user.get("/user")
    assert r.status_code == 200
    assert r.json()["login"] == "testuser"


def test_get_ssh_keys(as_user):
    svc = MagicMock()
    svc.get_ssh_keys.return_value = User(login="testuser", sshkeys=["ssh-rsa AAAA..."])
    app.dependency_overrides[get_users_service] = lambda: svc
    r = as_user.get("/user/keys")
    assert r.status_code == 200


def test_delete_ssh_key(as_user):
    svc = MagicMock()
    svc.delete_ssh_key.return_value = None
    app.dependency_overrides[get_users_service] = lambda: svc
    r = as_user.delete("/user/keys/0")
    assert r.status_code == 200


def test_delete_ssh_key_out_of_range(as_user):
    svc = MagicMock()
    svc.delete_ssh_key.side_effect = IndexError("bad index")
    app.dependency_overrides[get_users_service] = lambda: svc
    r = as_user.delete("/user/keys/99")
    assert r.status_code == 400


# ─── groups ────────────────────────────────────────────────────────────────────


def test_get_groups_user_gets_403(as_user):
    r = as_user.get("/groups")
    assert r.status_code == 403


def test_get_groups(as_admin):
    svc = MagicMock()
    svc.get_groups.return_value = []
    app.dependency_overrides[get_users_service] = lambda: svc
    r = as_admin.get("/groups")
    assert r.status_code == 200
    assert r.json() == []


# ─── drawgantt ─────────────────────────────────────────────────────────────────


def test_get_drawgantt_experiments(client):
    svc = AsyncMock()
    svc.get_experiments_drawgantt.return_value = []
    app.dependency_overrides[get_experiments_service] = lambda: svc
    r = client.get(
        "/drawgantt/experiments?start=2024-01-01T00:00:00&stop=2024-01-02T00:00:00"
    )
    assert r.status_code == 200
    assert r.json() == {"items": []}


def test_get_drawgantt_nodes(client):
    svc = AsyncMock()
    svc.get_nodes_drawgantt.return_value = []
    app.dependency_overrides[get_experiments_service] = lambda: svc
    r = client.get(
        "/drawgantt/nodes?start=2024-01-01T00:00:00&stop=2024-01-02T00:00:00"
    )
    assert r.status_code == 200


# ─── sites ─────────────────────────────────────────────────────────────────────


def test_get_sites(client):
    svc = AsyncMock()
    svc.get_sites.return_value = Sites(items=[])
    app.dependency_overrides[get_experiments_service] = lambda: svc
    r = client.get("/sites")
    assert r.status_code == 200


def test_get_sites_details(client):
    svc = AsyncMock()
    svc.get_sites_details.return_value = Sites(items=[])
    app.dependency_overrides[get_experiments_service] = lambda: svc
    r = client.get("/sites/details")
    assert r.status_code == 200


# ─── statistics ────────────────────────────────────────────────────────────────


def test_statistics_user_gets_403(as_user):
    r = as_user.get("/statistics/users")
    assert r.status_code == 403


def test_get_users_statistics(as_admin):
    svc = MagicMock()
    svc.get_statistics.return_value = [{"login": "alice"}]
    app.dependency_overrides[get_statistics_service] = lambda: svc
    r = as_admin.get("/statistics/users")
    assert r.status_code == 200


def test_get_experiments_statistics(as_admin):
    svc = MagicMock()
    svc.get_statistics.return_value = []
    app.dependency_overrides[get_statistics_service] = lambda: svc
    r = as_admin.get("/statistics/experiments?offset=0")
    assert r.status_code == 200


def test_get_experiments_statistics_invalid_offset(as_admin):
    r = as_admin.get("/statistics/experiments?offset=-1")
    assert r.status_code == 400


def test_update_statistics(as_admin):
    from app.core.deps import (
        get_experiments_service,
        get_statistics_service,
        get_users_service,
    )

    stats_svc = MagicMock()
    stats_svc.statistics_file_exists.return_value = False
    stats_svc.save_statistics.return_value = None
    users_svc = MagicMock()
    users_svc.get_users.return_value = []
    exp_svc = AsyncMock()
    exp_svc.get_experiments_total.return_value = {"terminated": 0}
    exp_svc.get_experiments.return_value = []
    app.dependency_overrides[get_statistics_service] = lambda: stats_svc
    app.dependency_overrides[get_users_service] = lambda: users_svc
    app.dependency_overrides[get_experiments_service] = lambda: exp_svc
    r = as_admin.put("/statistics")
    assert r.status_code == 200


# ─── oar (prologue/epilogue) ───────────────────────────────────────────────────


def test_oar_prologue(as_admin):
    svc = AsyncMock()
    svc.start_experiment.return_value = None
    app.dependency_overrides[get_experiment_service] = lambda: svc
    r = as_admin.post("/oar/prologue", json={"jobid": 42})
    assert r.status_code == 200
    svc.start_experiment.assert_awaited_once_with(42)


def test_oar_prologue_accepts_legacy_id(as_admin):
    svc = AsyncMock()
    svc.start_experiment.return_value = None
    app.dependency_overrides[get_experiment_service] = lambda: svc
    r = as_admin.post("/oar/prologue", json={"id": 42})
    assert r.status_code == 200
    svc.start_experiment.assert_awaited_once_with(42)


def test_oar_epilogue(as_admin):
    svc = AsyncMock()
    svc.stop_experiment_sites.return_value = None
    app.dependency_overrides[get_experiment_service] = lambda: svc
    r = as_admin.post("/oar/epilogue", json={"jobid": 42})
    assert r.status_code == 200
    svc.stop_experiment_sites.assert_awaited_once_with(42)


def test_oar_prologue_requires_admin(as_user):
    r = as_user.post("/oar/prologue", json={"jobid": 42})
    assert r.status_code == 403


def test_oar_epilogue_requires_admin(as_user):
    r = as_user.post("/oar/epilogue", json={"jobid": 42})
    assert r.status_code == 403


def test_oar_prologue_missing_id(as_admin):
    r = as_admin.post("/oar/prologue", json={})
    assert r.status_code == 400


def test_oar_epilogue_missing_id(as_admin):
    r = as_admin.post("/oar/epilogue", json={})
    assert r.status_code == 400


# ─── users — missing coverage ──────────────────────────────────────────────────


def test_create_user_self_registration_public(client):
    # Anonymous self-registration is allowed and creates an inactive account.
    svc = MagicMock()
    svc.create_user = AsyncMock(return_value=_USER)
    app.dependency_overrides[is_optional_admin] = lambda: False
    app.dependency_overrides[get_users_service] = lambda: svc
    r = client.post("/users", json={"login": "alice", "email": "a@b.com"})
    assert r.status_code == 200
    assert svc.create_user.await_args.args[0].status == "inactive"


def test_create_user_admin(as_admin):
    svc = MagicMock()
    svc.create_user = AsyncMock(return_value=_USER)
    app.dependency_overrides[is_optional_admin] = lambda: True
    app.dependency_overrides[get_users_service] = lambda: svc
    r = as_admin.post(
        "/users",
        json={
            "login": "newuser",
            "firstName": "New",
            "lastName": "User",
            "email": "new@example.com",
            "status": "active",
        },
    )
    assert r.status_code == 200
    assert svc.create_user.await_args.args[0].status == "active"


def test_modify_user_user_gets_403(as_user):
    r = as_user.put("/users/alice", json={"firstName": "Alice"})
    assert r.status_code == 403


def test_modify_user_admin(as_admin):
    svc = MagicMock()
    svc.modify_user = AsyncMock(return_value=None)
    app.dependency_overrides[get_users_service] = lambda: svc
    r = as_admin.put("/users/alice", json={"firstName": "Alice"})
    assert r.status_code == 200


def test_delete_user_user_gets_403(as_user):
    r = as_user.delete("/users/alice")
    assert r.status_code == 403


def test_delete_user_admin(as_admin):
    svc = MagicMock()
    svc.delete_user = AsyncMock(return_value=None)
    app.dependency_overrides[get_users_service] = lambda: svc
    r = as_admin.delete("/users/alice")
    assert r.status_code == 200
    # The admin route always hard-deletes the LDAP account.
    assert svc.delete_user.await_args.kwargs["admin"] is True
    assert svc.delete_user.await_args.kwargs["mailing_list"] is True


def test_delete_activation_files_user_gets_403(as_user):
    r = as_user.delete("/users/activate/files")
    assert r.status_code == 403


def test_delete_activation_files_admin(as_admin):
    svc = MagicMock()
    svc.purge_expired_activation_files.return_value = None
    app.dependency_overrides[get_users_service] = lambda: svc
    r = as_admin.delete("/users/activate/files")
    assert r.status_code == 200


def test_reset_password_is_public(client):
    """reset_password must be accessible without auth (matches Java original)."""
    svc = MagicMock()
    svc.get_user.return_value = _USER
    svc.reset_password = AsyncMock(return_value=None)
    app.dependency_overrides[get_users_service] = lambda: svc
    r = client.post("/users/reset_password", json={"login": "alice"})
    assert r.status_code == 200


def test_reset_password_missing_login(client):
    r = client.post("/users/reset_password", json={})
    assert r.status_code == 400


# ─── user (self) — missing coverage ───────────────────────────────────────────


def test_set_ssh_keys(as_user):
    svc = MagicMock()
    svc.set_ssh_keys.return_value = None
    app.dependency_overrides[get_users_service] = lambda: svc
    r = as_user.post("/user/keys", json={"sshkeys": ["ssh-rsa AAAA"]})
    assert r.status_code == 200


def test_set_ssh_keys_no_auth(client):
    r = client.post("/user/keys", json={"sshkeys": []})
    assert r.status_code == 401


def test_update_password_no_auth(client):
    r = client.put(
        "/user/password",
        json={
            "old_password": "old",
            "new_password": "New1!",
            "confirm_new_password": "New1!",
        },
    )
    assert r.status_code == 401


def test_update_password(as_user):
    svc = MagicMock()
    svc.set_password.return_value = None
    app.dependency_overrides[get_users_service] = lambda: svc
    r = as_user.put(
        "/user/password",
        json={
            "old_password": "old",
            "new_password": "New1!",
            "confirm_new_password": "New1!",
        },
    )
    assert r.status_code == 200


def test_modify_user_self_no_auth(client):
    r = client.put("/user", json={"firstName": "Alice"})
    assert r.status_code == 401


def test_modify_user_self(as_user):
    svc = MagicMock()
    svc.modify_user = AsyncMock(return_value=None)
    app.dependency_overrides[get_users_service] = lambda: svc
    r = as_user.put("/user", json={"firstName": "Alice"})
    assert r.status_code == 200


def test_delete_user_self_no_auth(client):
    r = client.delete("/user")
    assert r.status_code == 401


def test_delete_user_self(as_user):
    svc = MagicMock()
    svc.delete_user = AsyncMock(return_value=None)
    app.dependency_overrides[get_users_service] = lambda: svc
    r = as_user.delete("/user")
    assert r.status_code == 200


# ─── groups — missing coverage ────────────────────────────────────────────────


def test_create_group_user_gets_403(as_user):
    r = as_user.post("/groups", json={"name": "newgroup"})
    assert r.status_code == 403


def test_create_group_admin(as_admin):
    from app.schemas.user import Group

    svc = MagicMock()
    svc.create_group.return_value = Group(name="newgroup")
    app.dependency_overrides[get_users_service] = lambda: svc
    r = as_admin.post("/groups", json={"name": "newgroup"})
    assert r.status_code == 200
    assert r.json()["name"] == "newgroup"


def test_delete_group_user_gets_403(as_user):
    r = as_user.delete("/groups/mygroup")
    assert r.status_code == 403


def test_delete_group_admin(as_admin):
    svc = MagicMock()
    svc.delete_group.return_value = None
    app.dependency_overrides[get_users_service] = lambda: svc
    r = as_admin.delete("/groups/mygroup")
    assert r.status_code == 200


# ─── firmwares — missing coverage ─────────────────────────────────────────────


def test_get_firmware_by_name(as_user):
    from app.schemas.firmware import Firmware

    svc = MagicMock()
    svc.get_firmware.return_value = Firmware(
        name="test", filename="test.elf", archi="m3"
    )
    app.dependency_overrides[get_firmware_service] = lambda: svc
    r = as_user.get("/firmwares/test")
    assert r.status_code == 200
    assert r.json()["name"] == "test"


def test_get_firmware_not_found(as_user):
    svc = MagicMock()
    svc.get_firmware.side_effect = FileNotFoundError("missing")
    app.dependency_overrides[get_firmware_service] = lambda: svc
    r = as_user.get("/firmwares/missing")
    assert r.status_code == 404


# ─── monitoring — missing coverage ────────────────────────────────────────────


def test_get_profile_by_name(as_user):
    from app.schemas.profile import M3Consumption, M3Profile

    svc = MagicMock()
    svc.get_profile.return_value = M3Profile(
        profilename="myprofile",
        nodearch="m3",
        consumption=M3Consumption(
            current=True, voltage=True, power=True, period=8244, average=1
        ),
    )
    app.dependency_overrides[get_profiles_service] = lambda: svc
    r = as_user.get("/monitoring/myprofile")
    assert r.status_code == 200
    assert r.json()["profilename"] == "myprofile"


def test_get_profile_not_found(as_user):
    svc = MagicMock()
    svc.get_profile.side_effect = FileNotFoundError("missing")
    app.dependency_overrides[get_profiles_service] = lambda: svc
    r = as_user.get("/monitoring/missing")
    assert r.status_code == 404


def test_modify_profile_no_auth(client):
    r = client.put(
        "/monitoring/myprofile", json={"profilename": "myprofile", "nodearch": "m3"}
    )
    assert r.status_code == 401


def test_modify_profile(as_user):
    svc = MagicMock()
    svc.modify_profile.return_value = None
    app.dependency_overrides[get_profiles_service] = lambda: svc
    r = as_user.put(
        "/monitoring/myprofile",
        json={
            "profilename": "myprofile",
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
    assert r.status_code == 200


def test_save_profile_no_auth(client):
    r = client.post("/monitoring", json={"profilename": "p", "nodearch": "m3"})
    assert r.status_code == 401


def test_save_profile(as_user):
    from app.schemas.profile import M3Consumption, M3Profile

    svc = MagicMock()
    svc.save_profile.return_value = M3Profile(
        profilename="p",
        nodearch="m3",
        consumption=M3Consumption(
            current=True, voltage=True, power=True, period=8244, average=1
        ),
    )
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
    assert r.status_code == 200


# ─── experiments — missing coverage ───────────────────────────────────────────


def test_get_experiments_all_total_user_gets_403(as_user):
    r = as_user.get("/experiments/total/all")
    assert r.status_code == 403


def test_get_experiments_all_total_admin(as_admin):
    svc = AsyncMock()
    svc.get_experiments_total.return_value = {"terminated": 5}
    app.dependency_overrides[get_experiments_service] = lambda: svc
    r = as_admin.get("/experiments/total/all")
    assert r.status_code == 200


def test_get_experiments_user_total_user_gets_403(as_user):
    r = as_user.get("/experiments/total/users/alice")
    assert r.status_code == 403


def test_get_experiments_user_total_admin(as_admin):
    svc = AsyncMock()
    svc.get_experiments_total_user.return_value = {"terminated": 2}
    app.dependency_overrides[get_experiments_service] = lambda: svc
    r = as_admin.get("/experiments/total/users/alice")
    assert r.status_code == 200


def test_get_all_experiments_limit_exceeded(as_admin):
    r = as_admin.get("/experiments/all?limit=501")
    assert r.status_code == 400


def test_submit_experiment_as_user_user_gets_403(as_user):
    r = as_user.post("/experiments/alice")
    assert r.status_code == 403


# ─── statistics — missing coverage ────────────────────────────────────────────


def test_get_experiments_offset_user_gets_403(as_user):
    r = as_user.get("/statistics/experiments/offset")
    assert r.status_code == 403


def test_get_experiments_offset_admin(as_admin):
    svc = MagicMock()
    svc.get_statistics.return_value = [0, 1000]
    app.dependency_overrides[get_statistics_service] = lambda: svc
    r = as_admin.get("/statistics/experiments/offset")
    assert r.status_code == 200
    assert "offset" in r.json()


def test_get_experiments_offset_empty_when_missing(as_admin):
    svc = MagicMock()
    svc.get_statistics.side_effect = FileNotFoundError("missing")
    app.dependency_overrides[get_statistics_service] = lambda: svc
    r = as_admin.get("/statistics/experiments/offset")
    assert r.status_code == 200
    assert r.json()["offset"] == []


# ─── streaming access (streaming proxy) ───────────────────────────────────────


def test_get_experiment_streaming_access(as_proxy):
    svc = AsyncMock()
    svc.get_experiment_streaming_token.return_value = ("tok-42", "alice")
    ldap = MagicMock()
    ldap.get_uid_number.return_value = 20042
    destinations = MagicMock()
    destinations.get_destinations_access.return_value = []
    app.dependency_overrides[get_experiment_service] = lambda: svc
    app.dependency_overrides[get_ldap_client] = lambda: ldap
    app.dependency_overrides[get_destinations_service] = lambda: destinations
    r = as_proxy.get("/experiments/42/streaming")
    assert r.status_code == 200
    assert r.json() == {
        "token": "tok-42",
        "owner": "alice",
        "account_id": 20042,
        "destinations": [],
    }
    ldap.get_uid_number.assert_called_once_with("alice")


def test_get_experiment_streaming_access_no_token(as_proxy):
    svc = AsyncMock()
    svc.get_experiment_streaming_token.side_effect = FileNotFoundError("no token")
    app.dependency_overrides[get_experiment_service] = lambda: svc
    app.dependency_overrides[get_ldap_client] = lambda: MagicMock()
    r = as_proxy.get("/experiments/42/streaming")
    assert r.status_code == 404


@pytest.mark.parametrize(
    "path", ["/experiments/42/streaming", "/users/alice/streaming/destinations"]
)
def test_streaming_proxy_routes_refused(client, path):
    app.dependency_overrides[get_experiment_service] = lambda: AsyncMock()
    app.dependency_overrides[get_destinations_service] = lambda: MagicMock()
    app.dependency_overrides[get_settings] = lambda: Settings.model_construct(
        streaming_admin_token="proxy-token"
    )
    # admin login, no token, wrong token
    app.dependency_overrides[get_current_user] = lambda: _ADMIN
    app.dependency_overrides[get_admin_user] = lambda: _ADMIN
    assert client.get(path, auth=("admin", "pass")).status_code == 401
    assert client.get(path).status_code == 401
    r = client.get(path, headers={"Authorization": "Bearer bad"})
    assert r.status_code == 401
    # token not set in the testbed manager: always refused
    app.dependency_overrides[get_settings] = lambda: Settings.model_construct(
        streaming_admin_token=""
    )
    r = client.get(path, headers={"Authorization": "Bearer "})
    assert r.status_code == 401


def test_get_user_streaming(as_user):
    ldap = MagicMock()
    ldap.get_uid_number.return_value = 20042
    app.dependency_overrides[get_ldap_client] = lambda: ldap
    r = as_user.get("/user/streaming")
    assert r.status_code == 200
    assert r.json() == {"login": "testuser", "account_id": 20042}
    ldap.get_uid_number.assert_called_once_with("testuser")


def test_get_user_streaming_no_auth(client):
    assert client.get("/user/streaming").status_code == 401


# ─── streaming destinations ───────────────────────────────────────────────────


def test_streaming_destinations_crud(as_user):
    from app.schemas.streaming import StreamingDestinationInfo

    svc = MagicMock()
    svc.get_destinations.return_value = [
        StreamingDestinationInfo(
            name="mylab", url="https://lab.test/write", auth="token", secret_set=True
        )
    ]
    app.dependency_overrides[get_destinations_service] = lambda: svc
    r = as_user.get("/user/streaming/destinations")
    assert r.status_code == 200
    assert r.json() == [
        {
            "name": "mylab",
            "url": "https://lab.test/write",
            "auth": "token",
            "secret_set": True,
        }
    ]
    body = {"name": "mylab", "url": "https://lab.test/write", "auth": "token"}
    assert (
        as_user.post(
            "/user/streaming/destinations", json=body | {"secret": "t"}
        ).status_code
        == 200
    )
    saved = svc.save_destination.call_args[0]
    assert (saved[0].secret, saved[1]) == ("t", "testuser")
    assert (
        as_user.put("/user/streaming/destinations/mylab", json=body).status_code == 200
    )
    assert svc.modify_destination.call_args[0][1:] == ("testuser", "mylab")
    svc.delete_destination.side_effect = ValueError("used by the profiles: p1")
    r = as_user.delete("/user/streaming/destinations/mylab")
    assert r.status_code == 400
    svc.delete_destination.side_effect = FileNotFoundError("no")
    assert as_user.delete("/user/streaming/destinations/x").status_code == 404


def test_streaming_destination_test(as_user):
    from app.services.destinations_service import StreamingProxyError

    svc = MagicMock()
    svc.test_destination = AsyncMock(return_value={"ok": True, "error": None})
    app.dependency_overrides[get_destinations_service] = lambda: svc
    r = as_user.post("/user/streaming/destinations/mylab/test")
    assert r.status_code == 200
    assert r.json() == {"ok": True, "error": None}
    svc.test_destination.assert_awaited_once_with("mylab", "testuser")

    svc.test_destination.side_effect = FileNotFoundError("no")
    assert as_user.post("/user/streaming/destinations/x/test").status_code == 404
    svc.test_destination.side_effect = StreamingProxyError("down", unavailable=True)
    assert as_user.post("/user/streaming/destinations/x/test").status_code == 503
    svc.test_destination.side_effect = StreamingProxyError("403", unavailable=False)
    assert as_user.post("/user/streaming/destinations/x/test").status_code == 502


def test_streaming_destination_test_no_auth(client):
    assert client.post("/user/streaming/destinations/mylab/test").status_code == 401


def test_streaming_destinations_no_auth(client):
    assert client.get("/user/streaming/destinations").status_code == 401


def test_get_experiment_streaming_access_destinations(as_proxy):
    from app.schemas.streaming import StreamingDestinationAccess

    svc = AsyncMock()
    svc.get_experiment_streaming_token.return_value = ("tok-42", "alice")
    ldap = MagicMock()
    ldap.get_uid_number.return_value = 20042
    destinations = MagicMock()
    destinations.get_destinations_access.return_value = [
        StreamingDestinationAccess(
            name="mylab", url="https://lab.test/write", auth="token", secret="t"
        )
    ]
    app.dependency_overrides[get_experiment_service] = lambda: svc
    app.dependency_overrides[get_ldap_client] = lambda: ldap
    app.dependency_overrides[get_destinations_service] = lambda: destinations
    r = as_proxy.get("/experiments/42/streaming")
    assert r.json()["destinations"] == [
        {
            "name": "mylab",
            "url": "https://lab.test/write",
            "auth": "token",
            "secret": "t",
        }
    ]
    destinations.get_destinations_access.assert_called_once_with("alice")


def test_get_user_streaming_destinations_proxy(as_proxy):
    destinations = MagicMock()
    destinations.get_destinations_access.return_value = []
    app.dependency_overrides[get_destinations_service] = lambda: destinations
    assert as_proxy.get("/users/alice/streaming/destinations").json() == []
    destinations.get_destinations_access.assert_called_once_with("alice")
    assert as_proxy.get("/users/a.b/streaming/destinations").status_code == 400
