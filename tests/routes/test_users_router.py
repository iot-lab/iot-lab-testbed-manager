# SPDX-FileCopyrightText: 2026 Inria
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Coverage tests for users and user routers — error branches and edge cases."""

from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient

from app.core.deps import get_users_service
from app.core.security import get_admin_user, get_current_user, is_optional_admin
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
def as_user(client):
    app.dependency_overrides[get_current_user] = lambda: _USER
    app.dependency_overrides[get_admin_user] = lambda: (_ for _ in ()).throw(
        HTTPException(403, "Admin role required")
    )
    return client


@pytest.fixture
def as_admin(client):
    app.dependency_overrides[get_current_user] = lambda: _ADMIN
    app.dependency_overrides[get_admin_user] = lambda: _ADMIN
    return client


# ─── /users (admin) ────────────────────────────────────────────────────────────


class TestGetUsers:
    def test_403_on_permission_error(self, as_admin):
        svc = MagicMock()
        svc.get_users.side_effect = PermissionError("forbidden")
        app.dependency_overrides[get_users_service] = lambda: svc
        r = as_admin.get("/users")
        assert r.status_code == 403

    def test_500_on_exception(self, as_admin):
        svc = MagicMock()
        svc.get_users.side_effect = RuntimeError("ldap down")
        app.dependency_overrides[get_users_service] = lambda: svc
        r = as_admin.get("/users")
        assert r.status_code == 500

    def test_400_on_value_error(self, as_admin):
        svc = MagicMock()
        svc.get_users.side_effect = ValueError("bad filter")
        app.dependency_overrides[get_users_service] = lambda: svc
        r = as_admin.get("/users")
        assert r.status_code == 400


class TestGetUserByLogin:
    def test_404_on_not_found(self, as_admin):
        svc = MagicMock()
        svc.get_user.side_effect = FileNotFoundError("not found")
        app.dependency_overrides[get_users_service] = lambda: svc
        r = as_admin.get("/users/missing")
        assert r.status_code == 404

    def test_500_on_exception(self, as_admin):
        svc = MagicMock()
        svc.get_user.side_effect = RuntimeError("ldap error")
        app.dependency_overrides[get_users_service] = lambda: svc
        r = as_admin.get("/users/alice")
        assert r.status_code == 500


class TestActivateUser:
    def test_404_on_not_found(self, client):
        svc = AsyncMock()
        svc.activate_user.side_effect = FileNotFoundError("hash not found")
        app.dependency_overrides[get_users_service] = lambda: svc
        r = client.post("/users/activate", json={"hash": "a" * 64})
        assert r.status_code == 404

    def test_500_on_exception(self, client):
        svc = AsyncMock()
        svc.activate_user.side_effect = RuntimeError("db error")
        app.dependency_overrides[get_users_service] = lambda: svc
        r = client.post("/users/activate", json={"hash": "a" * 64})
        assert r.status_code == 500


class TestSendUsersEmail:
    def test_500_on_exception(self, as_admin):
        svc = AsyncMock()
        svc.send_users_email.side_effect = RuntimeError("smtp error")
        app.dependency_overrides[get_users_service] = lambda: svc
        r = as_admin.post(
            "/users/email",
            json={"recipients": ["a@b.com"], "subject": "Hi", "body": "Hello"},
        )
        assert r.status_code == 500


class TestResetPassword:
    def test_500_on_exception(self, client):
        svc = MagicMock()
        svc.get_user.return_value = _USER
        svc.reset_password = AsyncMock(side_effect=RuntimeError("smtp error"))
        app.dependency_overrides[get_users_service] = lambda: svc
        r = client.post("/users/reset_password", json={"login": "alice"})
        assert r.status_code == 500

    def test_user_not_found(self, client):
        svc = MagicMock()
        svc.get_user.side_effect = FileNotFoundError("not found")
        app.dependency_overrides[get_users_service] = lambda: svc
        r = client.post("/users/reset_password", json={"login": "nobody"})
        assert r.status_code == 404

    def test_by_email_as_the_portal_sends_it(self, client):
        svc = MagicMock()
        svc.reset_password = AsyncMock(return_value=None)
        app.dependency_overrides[get_users_service] = lambda: svc
        r = client.post("/users/reset_password", json={"email": "alice@example.org"})
        assert r.status_code == 200
        svc.get_user.assert_not_called()
        assert svc.reset_password.call_args[0][0].email == "alice@example.org"

    def test_missing_identifier_is_400(self, client):
        svc = MagicMock()
        app.dependency_overrides[get_users_service] = lambda: svc
        r = client.post("/users/reset_password", json={})
        assert r.status_code == 400


class TestCreateUser:
    def test_400_on_value_error(self, as_admin):
        svc = MagicMock()
        svc.create_user = AsyncMock(side_effect=ValueError("user exists"))
        app.dependency_overrides[get_users_service] = lambda: svc
        r = as_admin.post("/users", json={"login": "alice", "email": "a@b.com"})
        assert r.status_code == 400

    def test_500_on_exception(self, as_admin):
        svc = MagicMock()
        svc.create_user = AsyncMock(side_effect=RuntimeError("ldap error"))
        app.dependency_overrides[get_users_service] = lambda: svc
        r = as_admin.post("/users", json={"login": "alice", "email": "a@b.com"})
        assert r.status_code == 500

    def test_admin_creates_active_account(self, client):
        svc = MagicMock()
        svc.create_user = AsyncMock(return_value=User(login="alice", status="active"))
        app.dependency_overrides[is_optional_admin] = lambda: True
        app.dependency_overrides[get_users_service] = lambda: svc
        r = client.post("/users", json={"login": "alice", "email": "a@b.com"})
        assert r.status_code == 200
        created = svc.create_user.await_args.args[0]
        assert created.status == "active"

    def test_admin_creates_batch_accounts(self, client):
        """?nbusers=N: <login>1..N, names = login, @iot-lab.info, batch group."""
        svc = MagicMock()
        svc.create_users_bulk = AsyncMock(
            side_effect=lambda users: [
                u.model_copy(update={"status": "active"}) for u in users
            ]
        )
        app.dependency_overrides[is_optional_admin] = lambda: True
        app.dependency_overrides[get_users_service] = lambda: svc
        r = client.post(
            "/users?nbusers=3",
            json={"login": "test", "organization": "Inria", "groups": ["demo"]},
        )
        assert r.status_code == 200
        body = r.json()
        assert [u["login"] for u in body] == ["test1", "test2", "test3"]
        generated = svc.create_users_bulk.await_args.args[0]
        assert generated[0].firstName == "test1"
        assert generated[0].lastName == "test1"
        assert generated[0].email == "test1@iot-lab.info"
        assert generated[0].organization == "Inria"
        assert generated[0].groups == {"demo", "training"}
        assert generated[2].login == "test3"
        svc.create_user.assert_not_called()

    def test_batch_accounts_refused_to_non_admin(self, client):
        svc = MagicMock()
        app.dependency_overrides[is_optional_admin] = lambda: False
        app.dependency_overrides[get_users_service] = lambda: svc
        r = client.post("/users?nbusers=2", json={"login": "test"})
        assert r.status_code == 405
        svc.create_users_bulk.assert_not_called()

    def test_anonymous_self_registers_inactive_account(self, client):
        svc = MagicMock()
        svc.create_user = AsyncMock(return_value=User(login="alice", status="inactive"))
        app.dependency_overrides[is_optional_admin] = lambda: False
        app.dependency_overrides[get_users_service] = lambda: svc
        r = client.post("/users", json={"login": "alice", "email": "a@b.com"})
        assert r.status_code == 200
        created = svc.create_user.await_args.args[0]
        assert created.status == "inactive"


class TestModifyUserAdmin:
    def test_400_on_value_error(self, as_admin):
        svc = MagicMock()
        svc.modify_user = AsyncMock(side_effect=ValueError("bad field"))
        app.dependency_overrides[get_users_service] = lambda: svc
        r = as_admin.put("/users/alice", json={"firstName": "Alice"})
        assert r.status_code == 400

    def test_500_on_exception(self, as_admin):
        svc = MagicMock()
        svc.modify_user = AsyncMock(side_effect=RuntimeError("ldap error"))
        app.dependency_overrides[get_users_service] = lambda: svc
        r = as_admin.put("/users/alice", json={"firstName": "Alice"})
        assert r.status_code == 500


class TestDeleteUserAdmin:
    def test_400_on_value_error(self, as_admin):
        svc = MagicMock()
        svc.delete_user = AsyncMock(side_effect=ValueError("bad request"))
        app.dependency_overrides[get_users_service] = lambda: svc
        r = as_admin.delete("/users/alice")
        assert r.status_code == 400

    def test_500_on_exception(self, as_admin):
        svc = MagicMock()
        svc.delete_user = AsyncMock(side_effect=RuntimeError("ldap error"))
        app.dependency_overrides[get_users_service] = lambda: svc
        r = as_admin.delete("/users/alice")
        assert r.status_code == 500


# ─── /user (self-service) ──────────────────────────────────────────────────────


class TestGetUserSelf:
    def test_500_on_exception(self, as_user):
        svc = MagicMock()
        svc.get_user.side_effect = RuntimeError("ldap error")
        app.dependency_overrides[get_users_service] = lambda: svc
        r = as_user.get("/user")
        assert r.status_code == 500

    def test_404_on_not_found(self, as_user):
        svc = MagicMock()
        svc.get_user.side_effect = FileNotFoundError("not found")
        app.dependency_overrides[get_users_service] = lambda: svc
        r = as_user.get("/user")
        assert r.status_code == 404


class TestGetSshKeys:
    def test_500_on_exception(self, as_user):
        svc = MagicMock()
        svc.get_ssh_keys.side_effect = RuntimeError("ldap error")
        app.dependency_overrides[get_users_service] = lambda: svc
        r = as_user.get("/user/keys")
        assert r.status_code == 500

    def test_404_on_not_found(self, as_user):
        svc = MagicMock()
        svc.get_ssh_keys.side_effect = FileNotFoundError("not found")
        app.dependency_overrides[get_users_service] = lambda: svc
        r = as_user.get("/user/keys")
        assert r.status_code == 404


class TestSetSshKeys:
    def test_500_on_exception(self, as_user):
        svc = MagicMock()
        svc.set_ssh_keys.side_effect = RuntimeError("ldap error")
        app.dependency_overrides[get_users_service] = lambda: svc
        r = as_user.post("/user/keys", json={"sshkeys": ["ssh-rsa AAA"]})
        assert r.status_code == 500


class TestDeleteSshKey:
    def test_500_on_exception(self, as_user):
        svc = MagicMock()
        svc.delete_ssh_key.side_effect = RuntimeError("ldap error")
        app.dependency_overrides[get_users_service] = lambda: svc
        r = as_user.delete("/user/keys/0")
        assert r.status_code == 500


class TestUpdatePassword:
    def test_400_on_value_error(self, as_user):
        svc = MagicMock()
        svc.set_password.side_effect = ValueError("wrong password")
        app.dependency_overrides[get_users_service] = lambda: svc
        r = as_user.put(
            "/user/password",
            json={
                "old_password": "wrong",
                "new_password": "New1!",
                "confirm_new_password": "New1!",
            },
        )
        assert r.status_code == 400

    def test_403_on_permission_error(self, as_user):
        svc = MagicMock()
        svc.set_password.side_effect = PermissionError("forbidden")
        app.dependency_overrides[get_users_service] = lambda: svc
        r = as_user.put(
            "/user/password",
            json={
                "old_password": "old",
                "new_password": "New1!",
                "confirm_new_password": "New1!",
            },
        )
        assert r.status_code == 403

    def test_500_on_exception(self, as_user):
        svc = MagicMock()
        svc.set_password.side_effect = RuntimeError("ldap error")
        app.dependency_overrides[get_users_service] = lambda: svc
        r = as_user.put(
            "/user/password",
            json={
                "old_password": "old",
                "new_password": "New1!",
                "confirm_new_password": "New1!",
            },
        )
        assert r.status_code == 500


class TestModifyUserSelf:
    def test_400_on_value_error(self, as_user):
        svc = MagicMock()
        svc.modify_user = AsyncMock(side_effect=ValueError("bad data"))
        app.dependency_overrides[get_users_service] = lambda: svc
        r = as_user.put("/user", json={"firstName": "Alice"})
        assert r.status_code == 400

    def test_500_on_exception(self, as_user):
        svc = MagicMock()
        svc.modify_user = AsyncMock(side_effect=RuntimeError("ldap error"))
        app.dependency_overrides[get_users_service] = lambda: svc
        r = as_user.put("/user", json={"firstName": "Alice"})
        assert r.status_code == 500


class TestDeleteUserSelf:
    def test_500_on_exception(self, as_user):
        svc = MagicMock()
        svc.delete_user = AsyncMock(side_effect=RuntimeError("ldap error"))
        app.dependency_overrides[get_users_service] = lambda: svc
        r = as_user.delete("/user")
        assert r.status_code == 500
