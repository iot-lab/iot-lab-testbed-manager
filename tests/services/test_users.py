# SPDX-FileCopyrightText: 2026 Inria
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Tests for UsersService."""

from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from app.schemas.user import Group, User


@pytest.fixture
def tmp_settings(tmp_path):
    s = MagicMock()
    s.experiments_home_path = str(tmp_path)
    s.experiments_profiles_path = "profiles"
    s.firmwares_path = "firmwares"
    s.smtp_host = "localhost"
    s.smtp_port = 25
    s.smtp_admin_email = "admin@iot-lab.info"
    s.web_api_url = "http://localhost:8080"
    s.streaming_admin_url = ""
    s.streaming_admin_token = ""
    s.tokens_file = ".iotlab-tokens.json"
    return s


@pytest.fixture
def ldap_client():
    return MagicMock()


@pytest.fixture(autouse=True)
def oar_client():
    """OAR client of the services built without one: no job by default"""
    oar = MagicMock()
    oar.get_jobs_details = AsyncMock(return_value=[])
    oar.stop_job = AsyncMock()
    with patch("app.services.users_service.OarClient", return_value=oar):
        yield oar


class TestUsersServiceSync:
    def test_get_users_delegates_to_ldap(self, tmp_settings, ldap_client):
        from app.services.users_service import UsersService

        ldap_client.get_users.return_value = [User(login="alice")]
        svc = UsersService(ldap_client, tmp_settings)
        result = svc.get_users()
        ldap_client.get_users.assert_called_once_with(None, None, None)
        assert result[0].login == "alice"

    def test_get_user_delegates_to_ldap(self, tmp_settings, ldap_client):
        from app.services.users_service import UsersService

        ldap_client.get_user.return_value = User(login="alice")
        svc = UsersService(ldap_client, tmp_settings)
        result = svc.get_user("alice")
        ldap_client.get_user.assert_called_once_with("alice")
        assert result.login == "alice"

    def test_get_user_not_found_raises_runtime(self, tmp_settings, ldap_client):
        from app.clients.ldap_client import LdapException
        from app.services.users_service import UsersService

        ldap_client.get_user.side_effect = LdapException("not found")
        svc = UsersService(ldap_client, tmp_settings)
        with pytest.raises(FileNotFoundError, match="doesn't exist"):
            svc.get_user("missing")

    def test_get_ssh_keys(self, tmp_settings, ldap_client):
        from app.services.users_service import UsersService

        ldap_client.get_user_ssh_key.return_value = User(
            login="alice", sshkeys=["ssh-rsa AAAA"]
        )
        svc = UsersService(ldap_client, tmp_settings)
        result = svc.get_ssh_keys("alice")
        assert result.sshkeys == ["ssh-rsa AAAA"]

    def test_set_password_mismatch(self, tmp_settings, ldap_client):
        from app.services.users_service import UsersService

        svc = UsersService(ldap_client, tmp_settings)
        with pytest.raises(ValueError, match="mismatch"):
            svc.set_password("alice", "old", "new1", "new2")

    def test_set_password_invalid(self, tmp_settings, ldap_client):
        from app.services.users_service import UsersService

        svc = UsersService(ldap_client, tmp_settings)
        with pytest.raises((ValueError, RuntimeError)):
            svc.set_password("alice", "old", "weak", "weak")

    def test_is_admin_true(self, tmp_settings, ldap_client):
        from app.services.users_service import UsersService

        ldap_client.is_user_admin.return_value = True
        svc = UsersService(ldap_client, tmp_settings)
        assert svc.is_admin(User(login="admin")) is True

    def test_is_admin_false(self, tmp_settings, ldap_client):
        from app.services.users_service import UsersService

        ldap_client.is_user_admin.return_value = False
        svc = UsersService(ldap_client, tmp_settings)
        assert svc.is_admin(User(login="alice")) is False

    def test_get_groups(self, tmp_settings, ldap_client):
        from app.services.users_service import UsersService

        ldap_client.get_groups.return_value = [Group(name="admins")]
        svc = UsersService(ldap_client, tmp_settings)
        result = svc.get_groups()
        assert result[0].name == "admins"

    def test_create_group(self, tmp_settings, ldap_client):
        from app.services.users_service import UsersService

        g = Group(name="newgroup")
        ldap_client.add_group.return_value = g
        svc = UsersService(ldap_client, tmp_settings)
        svc.create_group(g)
        ldap_client.add_group.assert_called_once_with(g)

    def test_delete_ssh_key_valid_index(self, tmp_settings, ldap_client):
        from app.services.users_service import UsersService

        ldap_client.get_user_ssh_key.return_value = User(
            login="alice", sshkeys=["key0", "key1"]
        )
        ldap_client.modify_user_ssh_key.return_value = None
        svc = UsersService(ldap_client, tmp_settings)
        svc.delete_ssh_key("alice", 0)
        call_arg = ldap_client.modify_user_ssh_key.call_args[0][0]
        assert call_arg.sshkeys == ["key1"]

    def test_delete_ssh_key_invalid_index(self, tmp_settings, ldap_client):
        from app.services.users_service import UsersService

        ldap_client.get_user_ssh_key.return_value = User(
            login="alice", sshkeys=["key0"]
        )
        svc = UsersService(ldap_client, tmp_settings)
        with pytest.raises(IndexError, match="Bad ssh key index"):
            svc.delete_ssh_key("alice", 5)

    def test_purge_expired_activation_files(self, tmp_settings, ldap_client):
        import os
        import time

        from app.services.users_service import UsersService

        svc = UsersService(ldap_client, tmp_settings)
        users_dir = Path(tmp_settings.experiments_home_path) / "users"
        users_dir.mkdir(parents=True)
        old_file = users_dir / "old.json"
        old_file.write_text("{}")
        old_mtime = time.time() - 90000
        os.utime(old_file, (old_mtime, old_mtime))
        fresh_file = users_dir / "fresh.json"
        fresh_file.write_text("{}")
        svc.purge_expired_activation_files()
        assert not old_file.exists()
        assert fresh_file.exists()


class TestUsersServiceAsync:
    @pytest.mark.anyio
    async def test_create_user_inactive_saves_activation_file(
        self, tmp_settings, ldap_client
    ):
        from app.services.users_service import UsersService

        ldap_client.is_user_exist.return_value = False
        svc = UsersService(ldap_client, tmp_settings)
        user = User(
            login="alice",
            firstName="Alice",
            lastName="Smith",
            email="alice@example.com",
            status="inactive",
            category="Academic",
            organization="INRIA",
            city="Grenoble",
            country="France",
        )
        with patch(
            "app.services.users_service._send_tmpl", new_callable=AsyncMock
        ) as mock_send:
            result = await svc.create_user(user)
        assert result.sha256hash is not None
        assert len(result.sha256hash) == 64
        assert mock_send.call_count == 2

    @pytest.mark.anyio
    async def test_create_user_active_adds_to_ldap(self, tmp_settings, ldap_client):
        from app.services.users_service import UsersService

        ldap_client.is_user_exist.return_value = False
        ldap_client.add_user.return_value = User(login="alice", status="active")
        svc = UsersService(ldap_client, tmp_settings)
        user = User(
            login="alice",
            firstName="Alice",
            lastName="Smith",
            email="alice@example.com",
            status="active",
        )
        with patch("app.services.users_service._send_tmpl", new_callable=AsyncMock):
            with patch("app.services.users_service._send", new_callable=AsyncMock):
                await svc.create_user(user, mailing_list=True)
        ldap_client.add_user.assert_called_once()

    @pytest.mark.anyio
    async def test_create_user_already_exists(self, tmp_settings, ldap_client):
        from app.services.users_service import UsersService

        ldap_client.is_user_exist.return_value = True
        svc = UsersService(ldap_client, tmp_settings)
        user = User(
            login="alice",
            firstName="Alice",
            lastName="Smith",
            email="alice@example.com",
            status="active",
        )
        with pytest.raises(ValueError, match="already exist"):
            await svc.create_user(user)

    @pytest.mark.anyio
    async def test_activate_user_calls_ldap(self, tmp_settings, ldap_client):
        from app.services.users_service import UsersService, _save_activation_file

        ldap_client.add_user.return_value = User(
            login="alice",
            email="alice@test.com",
            firstName="A",
            lastName="S",
            status="active",
        )
        svc = UsersService(ldap_client, tmp_settings)
        user = User(
            login="alice",
            firstName="Alice",
            lastName="Smith",
            email="alice@test.com",
            status="active",
        )
        sha = _save_activation_file(tmp_settings, user)
        with patch("app.services.users_service._send_tmpl", new_callable=AsyncMock):
            with patch("app.services.users_service._send", new_callable=AsyncMock):
                await svc.activate_user(sha)
        ldap_client.add_user.assert_called_once()

    @pytest.mark.anyio
    async def test_activate_user_missing_hash(self, tmp_settings, ldap_client):
        from app.services.users_service import UsersService

        svc = UsersService(ldap_client, tmp_settings)
        with pytest.raises(FileNotFoundError):
            await svc.activate_user("a" * 64)

    @pytest.mark.anyio
    async def test_activate_user_with_provided_password(
        self, tmp_settings, ldap_client
    ):
        from app.services.users_service import UsersService, _save_activation_file

        created = User(
            login="alice",
            email="alice@test.com",
            firstName="A",
            lastName="S",
            status="active",
        )
        ldap_client.add_user.return_value = created
        svc = UsersService(ldap_client, tmp_settings)
        user = User(
            login="alice",
            firstName="Alice",
            lastName="Smith",
            email="alice@test.com",
            status="active",
        )
        user.password = "Secret1!"
        sha = _save_activation_file(tmp_settings, user)
        with patch("app.services.users_service._send_tmpl", new_callable=AsyncMock):
            with patch("app.services.users_service._send", new_callable=AsyncMock):
                await svc.activate_user(sha)
        ldap_client.add_user.assert_called_once()

    @pytest.mark.anyio
    async def test_create_user_active_with_admin_email(self, tmp_settings, ldap_client):
        from app.services.users_service import UsersService

        ldap_client.is_user_exist.return_value = False
        ldap_client.add_user.return_value = User(login="alice", status="active")
        svc = UsersService(ldap_client, tmp_settings)
        user = User(
            login="alice",
            firstName="Alice",
            lastName="Smith",
            email="alice@example.com",
            status="active",
        )
        with patch("app.services.users_service._send_tmpl", new_callable=AsyncMock):
            await svc.create_user(user, send_admin_email=True)
        ldap_client.add_user.assert_called_once()

    @pytest.mark.anyio
    async def test_create_users_bulk_creates_all(self, tmp_settings, ldap_client):
        from app.services.users_service import UsersService

        ldap_client.is_user_exist.return_value = False
        ldap_client.add_user.side_effect = lambda u: u
        svc = UsersService(ldap_client, tmp_settings)
        users = [
            User(
                login="alice",
                firstName="Alice",
                lastName="A",
                email="a@x.com",
                status="active",
            ),
            User(
                login="bob01",
                firstName="Bob",
                lastName="B",
                email="b@x.com",
                status="active",
            ),
        ]
        with patch("app.services.users_service._send", new_callable=AsyncMock):
            result = await svc.create_users_bulk(users)
        assert len(result) == 2

    @pytest.mark.anyio
    async def test_create_users_bulk_existing_user_raises(
        self, tmp_settings, ldap_client
    ):
        from app.services.users_service import UsersService

        ldap_client.is_user_exist.return_value = True
        svc = UsersService(ldap_client, tmp_settings)
        users = [
            User(
                login="alice",
                firstName="Alice",
                lastName="A",
                email="a@x.com",
                status="active",
            )
        ]
        with pytest.raises(RuntimeError, match="Create users error"):
            await svc.create_users_bulk(users)

    @pytest.mark.anyio
    async def test_modify_user_no_changes(self, tmp_settings, ldap_client):
        from app.services.users_service import UsersService

        ldap_client.get_user.return_value = User(
            login="alice", email="alice@example.com", status="active"
        )
        ldap_client.modify_user.return_value = None
        svc = UsersService(ldap_client, tmp_settings)
        await svc.modify_user(User(login="alice"))

    @pytest.mark.anyio
    async def test_modify_user_email_change_updates_mailing_list(
        self, tmp_settings, ldap_client
    ):
        from app.services.users_service import UsersService

        ldap_client.get_user.return_value = User(
            login="alice", email="old@example.com", status="active"
        )
        ldap_client.modify_user.return_value = None
        svc = UsersService(ldap_client, tmp_settings)
        with patch(
            "app.services.users_service._send", new_callable=AsyncMock
        ) as mock_send:
            await svc.modify_user(User(login="alice", email="new@example.com"))
        assert mock_send.call_count == 2

    @pytest.mark.anyio
    async def test_modify_user_activate_sends_mailing_list(
        self, tmp_settings, ldap_client
    ):
        from app.services.users_service import UsersService

        ldap_client.get_user.return_value = User(
            login="alice", email="alice@example.com", status="inactive"
        )
        ldap_client.modify_user.return_value = None
        svc = UsersService(ldap_client, tmp_settings)
        with patch(
            "app.services.users_service._send", new_callable=AsyncMock
        ) as mock_send:
            await svc.modify_user(User(login="alice", status="active"))
        assert mock_send.call_count == 1

    @pytest.mark.anyio
    async def test_modify_user_deactivate_sends_del(self, tmp_settings, ldap_client):
        from app.services.users_service import UsersService

        ldap_client.get_user.return_value = User(
            login="alice", email="alice@example.com", status="active"
        )
        ldap_client.modify_user.return_value = None
        svc = UsersService(ldap_client, tmp_settings)
        with patch(
            "app.services.users_service._send", new_callable=AsyncMock
        ) as mock_send:
            await svc.modify_user(User(login="alice", status="inactive"))
        assert mock_send.call_count == 1

    @pytest.mark.anyio
    async def test_modify_user_deactivate_keeps_streamed_data(
        self, tmp_settings, ldap_client
    ):
        from app.services.users_service import UsersService

        tmp_settings.streaming_admin_url = "https://streaming-proxy/admin"
        ldap_client.get_user.return_value = User(
            login="alice", email="alice@example.com", status="active"
        )
        svc = UsersService(ldap_client, tmp_settings)
        with (
            patch("app.services.users_service._send", new_callable=AsyncMock),
            patch("app.services.users_service.RestClient") as rest_class,
        ):
            await svc.modify_user(User(login="alice", status="inactive"))
        rest_class.assert_not_called()

    @pytest.mark.anyio
    async def test_delete_user_deletes_streamed_data(self, tmp_settings, ldap_client):
        from app.services.users_service import UsersService

        tmp_settings.streaming_admin_url = "https://streaming-proxy/admin"
        tmp_settings.streaming_admin_token = "admin-token"
        ldap_client.get_user.return_value = User(
            login="alice", email="alice@example.com", status="active"
        )
        ldap_client.get_uid_number.return_value = 20042
        svc = UsersService(ldap_client, tmp_settings)
        with patch("app.services.users_service.RestClient") as rest_class:
            rest_class.return_value.delete = AsyncMock(return_value="")
            await svc.delete_user(User(login="alice"))
        rest_class.assert_called_once_with("https://streaming-proxy/admin")
        rest_class.return_value.delete.assert_awaited_once_with(
            "users/20042", headers={"Authorization": "Bearer admin-token"}
        )

    @pytest.mark.anyio
    async def test_streamed_data_deletion_best_effort(self, tmp_settings, ldap_client):
        from app.services.users_service import UsersService

        ldap_client.get_user.return_value = User(
            login="alice", email="alice@example.com", status="active"
        )
        svc = UsersService(ldap_client, tmp_settings)
        # disabled: no streaming proxy
        with patch("app.services.users_service.RestClient") as rest_class:
            await svc.delete_user(User(login="alice"))
        rest_class.assert_not_called()
        ldap_client.get_uid_number.assert_not_called()

        # unknown uidNumber, proxy error: the user is deleted anyway
        tmp_settings.streaming_admin_url = "https://streaming-proxy/admin"
        ldap_client.get_uid_number.side_effect = Exception("no uidNumber")
        with patch("app.services.users_service.RestClient") as rest_class:
            await svc.delete_user(User(login="alice"))
        rest_class.assert_not_called()

        ldap_client.get_uid_number.side_effect = None
        ldap_client.get_uid_number.return_value = 20042
        with patch("app.services.users_service.RestClient") as rest_class:
            rest_class.return_value.delete = AsyncMock(side_effect=OSError("down"))
            await svc.delete_user(User(login="alice"))
        rest_class.return_value.delete.assert_awaited_once()
        assert ldap_client.delete_user.call_count == 3

    @pytest.mark.anyio
    async def test_modify_user_ldap_error_raises_runtime(
        self, tmp_settings, ldap_client
    ):
        from app.clients.ldap_client import LdapException
        from app.services.users_service import UsersService

        ldap_client.get_user.side_effect = LdapException("fail")
        svc = UsersService(ldap_client, tmp_settings)
        with pytest.raises(RuntimeError, match="Modify user error"):
            await svc.modify_user(User(login="alice"))

    @pytest.mark.anyio
    async def test_delete_user_standard(self, tmp_settings, ldap_client):
        from app.services.users_service import UsersService

        ldap_client.get_user.return_value = User(
            login="alice", email="alice@example.com"
        )
        ldap_client.delete_user.return_value = None
        svc = UsersService(ldap_client, tmp_settings)
        await svc.delete_user(User(login="alice"))
        ldap_client.delete_user.assert_called_once()

    @pytest.mark.anyio
    async def test_delete_user_with_mailing_list(self, tmp_settings, ldap_client):
        from app.services.users_service import UsersService

        ldap_client.get_user.return_value = User(
            login="alice", email="alice@example.com"
        )
        ldap_client.delete_user.return_value = None
        svc = UsersService(ldap_client, tmp_settings)
        with patch(
            "app.services.users_service._send", new_callable=AsyncMock
        ) as mock_send:
            await svc.delete_user(User(login="alice"), mailing_list=True)
        mock_send.assert_awaited_once()

    @pytest.mark.anyio
    async def test_delete_user_iot_lab_email_skips_mailing_list(
        self, tmp_settings, ldap_client
    ):
        from app.services.users_service import UsersService

        ldap_client.get_user.return_value = User(
            login="admin", email="admin@iot-lab.info"
        )
        ldap_client.delete_user.return_value = None
        svc = UsersService(ldap_client, tmp_settings)
        with patch(
            "app.services.users_service._send", new_callable=AsyncMock
        ) as mock_send:
            await svc.delete_user(User(login="admin"), mailing_list=True)
        mock_send.assert_not_awaited()

    @pytest.mark.anyio
    async def test_delete_user_ldap_error_raises_runtime(
        self, tmp_settings, ldap_client
    ):
        from app.clients.ldap_client import LdapException
        from app.services.users_service import UsersService

        ldap_client.get_user.side_effect = LdapException("fail")
        svc = UsersService(ldap_client, tmp_settings)
        with pytest.raises(RuntimeError, match="Delete user error"):
            await svc.delete_user(User(login="alice"))

    @pytest.mark.anyio
    async def test_reset_password(self, tmp_settings, ldap_client):
        from app.services.users_service import UsersService

        ldap_client.reset_password.return_value = User(
            login="alice", email="alice@example.com"
        )
        svc = UsersService(ldap_client, tmp_settings)
        with patch("app.services.users_service._send_tmpl", new_callable=AsyncMock):
            await svc.reset_password(User(login="alice"))
        ldap_client.reset_password.assert_called_once()

    @pytest.mark.anyio
    async def test_reset_password_ldap_error_raises_runtime(
        self, tmp_settings, ldap_client
    ):
        from app.clients.ldap_client import LdapException
        from app.services.users_service import UsersService

        ldap_client.reset_password.side_effect = LdapException("fail")
        svc = UsersService(ldap_client, tmp_settings)
        with pytest.raises(RuntimeError, match="Reset password error"):
            await svc.reset_password(User(login="alice"))

    @pytest.mark.anyio
    async def test_send_users_email(self, tmp_settings, ldap_client):
        from app.services.users_service import UsersService

        svc = UsersService(ldap_client, tmp_settings)
        with patch(
            "app.services.users_service._send", new_callable=AsyncMock
        ) as mock_send:
            await svc.send_users_email(["a@x.com", "b@x.com"], "Hello", "Body")
        assert mock_send.call_count == 2


class TestUsersServiceSyncErrors:
    def test_get_users_ldap_error_raises_runtime(self, tmp_settings, ldap_client):
        from app.clients.ldap_client import LdapException
        from app.services.users_service import UsersService

        ldap_client.get_users.side_effect = LdapException("fail")
        svc = UsersService(ldap_client, tmp_settings)
        with pytest.raises(RuntimeError, match="Get users error"):
            svc.get_users()

    def test_get_ssh_keys_ldap_error_raises_runtime(self, tmp_settings, ldap_client):
        from app.clients.ldap_client import LdapException
        from app.services.users_service import UsersService

        ldap_client.get_user_ssh_key.side_effect = LdapException("fail")
        svc = UsersService(ldap_client, tmp_settings)
        with pytest.raises(RuntimeError, match="Get ssh keys error"):
            svc.get_ssh_keys("alice")

    def test_set_ssh_keys_ldap_error_raises_runtime(self, tmp_settings, ldap_client):
        from app.clients.ldap_client import LdapException
        from app.services.users_service import UsersService

        ldap_client.modify_user_ssh_key.side_effect = LdapException("fail")
        svc = UsersService(ldap_client, tmp_settings)
        with pytest.raises(RuntimeError, match="Set ssh keys error"):
            svc.set_ssh_keys(User(login="alice"))

    def test_set_password_valid(self, tmp_settings, ldap_client):
        from app.services.users_service import UsersService

        ldap_client.modify_password.return_value = None
        svc = UsersService(ldap_client, tmp_settings)
        svc.set_password("alice", "old", "Secret1!", "Secret1!")
        ldap_client.modify_password.assert_called_once()

    def test_set_password_ldap_error_raises_runtime(self, tmp_settings, ldap_client):
        from app.clients.ldap_client import LdapException
        from app.services.users_service import UsersService

        ldap_client.modify_password.side_effect = LdapException("fail")
        svc = UsersService(ldap_client, tmp_settings)
        with pytest.raises(RuntimeError, match="Set password error"):
            svc.set_password("alice", "old", "Secret1!", "Secret1!")

    def test_get_groups_ldap_error_raises_runtime(self, tmp_settings, ldap_client):
        from app.clients.ldap_client import LdapException
        from app.services.users_service import UsersService

        ldap_client.get_groups.side_effect = LdapException("fail")
        svc = UsersService(ldap_client, tmp_settings)
        with pytest.raises(RuntimeError, match="Get groups error"):
            svc.get_groups()

    def test_create_group_ldap_error_raises_runtime(self, tmp_settings, ldap_client):
        from app.clients.ldap_client import LdapException
        from app.services.users_service import UsersService

        ldap_client.add_group.side_effect = LdapException("fail")
        svc = UsersService(ldap_client, tmp_settings)
        with pytest.raises(RuntimeError, match="Add group error"):
            svc.create_group(Group(name="mygroup"))

    def test_delete_group_calls_ldap(self, tmp_settings, ldap_client):
        from app.services.users_service import UsersService

        ldap_client.delete_group.return_value = None
        svc = UsersService(ldap_client, tmp_settings)
        svc.delete_group(Group(name="mygroup"))
        ldap_client.delete_group.assert_called_once()

    def test_delete_group_ldap_error_raises_runtime(self, tmp_settings, ldap_client):
        from app.clients.ldap_client import LdapException
        from app.services.users_service import UsersService

        ldap_client.delete_group.side_effect = LdapException("fail")
        svc = UsersService(ldap_client, tmp_settings)
        with pytest.raises(RuntimeError, match="Delete group error"):
            svc.delete_group(Group(name="mygroup"))

    def test_is_admin_ldap_error_raises_runtime(self, tmp_settings, ldap_client):
        from app.clients.ldap_client import LdapException
        from app.services.users_service import UsersService

        ldap_client.is_user_admin.side_effect = LdapException("fail")
        svc = UsersService(ldap_client, tmp_settings)
        with pytest.raises(RuntimeError, match="Is admin error"):
            svc.is_admin(User(login="alice"))


class TestUsersServiceLogging:
    @pytest.mark.anyio
    async def test_modify_logs_changed_fields_only(
        self, tmp_settings, ldap_client, caplog
    ):
        import logging

        from app.services.users_service import UsersService

        ldap_client.get_user.return_value = User(
            login="alice", email="old@example.com", status="active"
        )
        svc = UsersService(ldap_client, tmp_settings)
        with (
            patch("app.services.users_service._send", new_callable=AsyncMock),
            caplog.at_level(logging.INFO, logger="app.services.users_service"),
        ):
            await svc.modify_user(
                User(login="alice", email="new@example.com", status="active")
            )
        assert (
            "User alice modified by alice: "
            "email 'old@example.com' -> 'new@example.com'" in caplog.text
        )
        assert "status" not in caplog.text

    @pytest.mark.anyio
    async def test_modify_logs_author_and_status_change(
        self, tmp_settings, ldap_client, caplog
    ):
        import logging

        from app.services.users_service import UsersService

        ldap_client.get_user.return_value = User(
            login="alice", email="a@example.com", status="active"
        )
        svc = UsersService(ldap_client, tmp_settings)
        with (
            patch("app.services.users_service._send", new_callable=AsyncMock),
            caplog.at_level(logging.INFO, logger="app.services.users_service"),
        ):
            await svc.modify_user(
                User(login="alice", status="inactive", password="Secret-pass1"),
                by="admin",
            )
        assert (
            "User alice modified by admin: status 'active' -> 'inactive'" in caplog.text
        )
        assert "Secret-pass1" not in caplog.text

    def test_changes_truncate_long_values_and_sort_sets(self):
        from app.services.users_service import _user_changes

        old = User(login="alice", groups={"b", "a"})
        new = User(login="alice", motivations="x" * 200, groups={"c", "a"})
        changes = _user_changes(old, new)
        assert "groups ['a', 'b'] -> ['a', 'c']" in changes
        assert "motivations None -> 'xxx" in changes
        assert changes.endswith("...")
        assert _user_changes(old, User(login="alice")) == "no change"

    @pytest.mark.anyio
    async def test_delete_is_logged(self, tmp_settings, ldap_client, caplog):
        import logging

        from app.services.users_service import UsersService

        ldap_client.get_user.return_value = User(login="bob", email="b@x.org")
        svc = UsersService(ldap_client, tmp_settings)
        with caplog.at_level(logging.INFO, logger="app.services.users_service"):
            await svc.delete_user(User(login="bob"))
        assert "User bob deleted" in caplog.text

    def test_password_change_is_logged_without_password(
        self, tmp_settings, ldap_client, caplog
    ):
        import logging

        from app.services.users_service import UsersService

        svc = UsersService(ldap_client, tmp_settings)
        with caplog.at_level(logging.INFO, logger="app.services.users_service"):
            svc.set_password("alice", "Old-pass1", "New-pass12", "New-pass12")
        assert "Password of alice changed" in caplog.text
        assert "New-pass12" not in caplog.text


class TestPasswordResetLinks:
    """Error branches of the reset by email; the flow is tested through the
    routes (tests/routes/test_password_reset.py)"""

    @pytest.fixture
    def svc(self, tmp_settings, ldap_client):
        from app.services.users_service import UsersService

        tmp_settings.ldap_user_web_password = "secret"
        ldap_client.get_user.return_value = User(
            login="alice", email="alice@example.org", status="active"
        )
        ldap_client.get_password_hashes.return_value = [b"{SSHA}old"]
        return UsersService(ldap_client, tmp_settings)

    def _valid(self, login="alice"):
        import time

        from app.services.users_service import reset_code

        expires = int(time.time()) + 600
        return expires, reset_code("secret", login, expires, [b"{SSHA}old"])

    @pytest.mark.anyio
    async def test_disabled(self, svc, tmp_settings):
        from app.services.users_service import ResetDisabledError

        tmp_settings.ldap_user_web_password = ""
        with pytest.raises(ResetDisabledError):
            await svc.request_password_reset(email="alice@example.org")
        with pytest.raises(ResetDisabledError):
            await svc.confirm_password_reset("alice", 1, "x", "Newpass1!xyz")

    @pytest.mark.anyio
    @pytest.mark.parametrize(
        "error",
        [
            "app.clients.ldap_client.LdapUnavailableError",
            "ldap3.core.exceptions.LDAPCommunicationError",
            "builtins.RuntimeError",
        ],
    )
    async def test_request_lookup_failure_is_silent(self, svc, ldap_client, error):
        import importlib

        module, _, name = error.rpartition(".")
        exc = getattr(importlib.import_module(module), name)("down")
        ldap_client.get_user_by_email.side_effect = exc
        with patch(
            "app.services.users_service._send_tmpl", new_callable=AsyncMock
        ) as send:
            await svc.request_password_reset(email="alice@example.org")
        send.assert_not_called()

    @pytest.mark.anyio
    async def test_request_account_without_email(self, svc, ldap_client):
        ldap_client.get_user.return_value = User(login="alice", status="active")
        with patch(
            "app.services.users_service._send_tmpl", new_callable=AsyncMock
        ) as send:
            await svc.request_password_reset(login="alice")
        send.assert_not_called()

    @pytest.mark.anyio
    async def test_confirm_ldap_unavailable(self, svc, ldap_client):
        from app.clients.ldap_client import LdapUnavailableError

        ldap_client.get_password_hashes.side_effect = LdapUnavailableError("down")
        expires, code = self._valid()
        with pytest.raises(RuntimeError, match="Reset password error"):
            await svc.confirm_password_reset("alice", expires, code, "Newpass1!xyz")

    @pytest.mark.anyio
    async def test_confirm_password_changed_meanwhile(self, svc, ldap_client):
        from app.clients.ldap_client import LdapException
        from app.services.users_service import InvalidResetCodeError

        ldap_client.replace_password.side_effect = LdapException("no such value")
        expires, code = self._valid()
        with pytest.raises(InvalidResetCodeError):
            await svc.confirm_password_reset("alice", expires, code, "Newpass1!xyz")

    @pytest.mark.anyio
    async def test_confirm_replace_ldap_unavailable(self, svc, ldap_client):
        from app.clients.ldap_client import LdapUnavailableError

        ldap_client.replace_password.side_effect = LdapUnavailableError("down")
        expires, code = self._valid()
        with pytest.raises(RuntimeError, match="Reset password error"):
            await svc.confirm_password_reset("alice", expires, code, "Newpass1!xyz")


def _job(job_id: int, state: str, user: str = "alice"):
    from app.schemas.oar import JobDetails

    return JobDetails(id=job_id, user=user, state=state)


class TestJobsOfLeavingUsers:
    """The waiting and running jobs of a deactivated or deleted user are
    deleted (nodes freed), best effort"""

    @pytest.mark.anyio
    async def test_deactivation_deletes_waiting_and_running_jobs(
        self, tmp_settings, ldap_client, oar_client, caplog
    ):
        import logging

        from app.services.user_jobs import PENDING_STATES
        from app.services.users_service import UsersService

        ldap_client.get_user.return_value = User(login="alice", status="active")
        oar_client.get_jobs_details.return_value = [
            _job(11, "Waiting"),
            _job(12, "Running"),
        ]
        svc = UsersService(ldap_client, tmp_settings)
        with (
            patch("app.services.users_service._send", new_callable=AsyncMock),
            caplog.at_level(logging.INFO, logger="app.services.user_jobs"),
        ):
            await svc.modify_user(User(login="alice", status="inactive"), by="admin")
        oar_client.get_jobs_details.assert_awaited_once_with(
            PENDING_STATES, "0", "0", include_nodes=False, user_login="alice"
        )
        assert [c.args for c in oar_client.stop_job.await_args_list] == [
            (11, "alice"),
            (12, "alice"),
        ]
        assert "Job 11 of alice deleted as alice (deactivation)" in caplog.text
        assert "Job 12 of alice deleted as alice (deactivation)" in caplog.text
        assert "2 of 2 job(s) of alice deleted" in caplog.text

    @pytest.mark.anyio
    async def test_other_changes_keep_the_jobs(
        self, tmp_settings, ldap_client, oar_client
    ):
        from app.services.users_service import UsersService

        ldap_client.get_user.return_value = User(login="alice", status="active")
        svc = UsersService(ldap_client, tmp_settings)
        await svc.modify_user(User(login="alice", firstName="Alice"))
        oar_client.get_jobs_details.assert_not_awaited()

    @pytest.mark.anyio
    async def test_delete_failure_logged_deactivation_done(
        self, tmp_settings, ldap_client, oar_client, caplog
    ):
        import logging

        from app.clients.oar_client import OarException
        from app.services.users_service import UsersService

        ldap_client.get_user.return_value = User(login="alice", status="active")
        oar_client.get_jobs_details.return_value = [
            _job(11, "Running"),
            _job(12, "Waiting"),
        ]
        oar_client.stop_job.side_effect = [OarException("OAR stop job error"), {}]
        tokens = MagicMock()
        tokens.revoke_all.return_value = 1
        svc = UsersService(ldap_client, tmp_settings, tokens)
        with (
            patch("app.services.users_service._send", new_callable=AsyncMock),
            caplog.at_level(logging.INFO, logger="app.services.user_jobs"),
        ):
            await svc.modify_user(User(login="alice", status="inactive"))
        ldap_client.modify_user.assert_called_once()
        tokens.revoke_all.assert_called_once_with("alice")
        errors = [r for r in caplog.records if r.levelno == logging.ERROR]
        assert len(errors) == 1
        assert "Job 11 of alice NOT deleted" in errors[0].getMessage()
        assert "Job 12 of alice deleted" in caplog.text

    @pytest.mark.anyio
    async def test_listing_failure_logged_deactivation_done(
        self, tmp_settings, ldap_client, oar_client, caplog
    ):
        import logging

        from app.clients.oar_client import OarException
        from app.services.users_service import UsersService

        ldap_client.get_user.return_value = User(login="alice", status="active")
        oar_client.get_jobs_details.side_effect = OarException("down")
        svc = UsersService(ldap_client, tmp_settings)
        with (
            patch("app.services.users_service._send", new_callable=AsyncMock),
            caplog.at_level(logging.ERROR, logger="app.services.user_jobs"),
        ):
            await svc.modify_user(User(login="alice", status="inactive"))
        ldap_client.modify_user.assert_called_once()
        assert "Jobs of alice NOT listed" in caplog.text

    @pytest.mark.anyio
    async def test_jobs_deleted_when_tokens_not_revoked(
        self, tmp_settings, ldap_client, oar_client
    ):
        from app.services.users_service import TokensRevocationError, UsersService

        ldap_client.get_user.return_value = User(login="alice", status="active")
        oar_client.get_jobs_details.return_value = [_job(11, "Running")]
        tokens = MagicMock()
        tokens.revoke_all.side_effect = OSError("read-only")
        svc = UsersService(ldap_client, tmp_settings, tokens)
        with pytest.raises(TokensRevocationError):
            await svc.modify_user(User(login="alice", status="inactive"))
        oar_client.stop_job.assert_awaited_once_with(11, "alice")

    @pytest.mark.anyio
    async def test_admin_deletion_deletes_jobs_before_the_account(
        self, tmp_settings, ldap_client, oar_client
    ):
        from app.services.users_service import UsersService

        order: list[str] = []
        ldap_client.get_user.return_value = User(login="alice", email="a@x.org")
        ldap_client.delete_user.side_effect = lambda *a: order.append("ldap")
        oar_client.get_jobs_details.return_value = [
            _job(11, "Hold"),
            _job(12, "Launching"),
        ]

        async def stop(job_id, login):
            order.append(f"job {job_id}")
            return {}

        oar_client.stop_job.side_effect = stop
        svc = UsersService(ldap_client, tmp_settings)
        await svc.delete_user(User(login="alice"), admin=True)
        # OAR deletes a job as its owner, an account it must still resolve
        assert order == ["job 11", "job 12", "ldap"]

    @pytest.mark.anyio
    async def test_admin_deletion_done_despite_a_failure(
        self, tmp_settings, ldap_client, oar_client
    ):
        from app.clients.oar_client import OarException
        from app.services.users_service import UsersService

        ldap_client.get_user.return_value = User(login="alice", email="a@x.org")
        oar_client.get_jobs_details.return_value = [_job(11, "Running")]
        oar_client.stop_job.side_effect = OarException("OAR stop job error")
        svc = UsersService(ldap_client, tmp_settings)
        await svc.delete_user(User(login="alice"), admin=True)
        ldap_client.delete_user.assert_called_once()

    @pytest.mark.anyio
    async def test_self_service_deletion_deletes_jobs(
        self, tmp_settings, ldap_client, oar_client
    ):
        from app.services.users_service import UsersService

        ldap_client.get_user.return_value = User(login="alice", email="a@x.org")
        oar_client.get_jobs_details.return_value = [_job(11, "toLaunch")]
        svc = UsersService(ldap_client, tmp_settings)
        await svc.delete_user(User(login="alice"), admin=False)
        ldap_client.delete_user.assert_called_once()
        oar_client.stop_job.assert_awaited_once_with(11, "alice")

    @pytest.mark.anyio
    async def test_jobs_of_another_user_kept(
        self, tmp_settings, ldap_client, oar_client
    ):
        from app.services.users_service import UsersService

        ldap_client.get_user.return_value = User(login="alice", email="a@x.org")
        oar_client.get_jobs_details.return_value = [_job(11, "Running", "bob")]
        svc = UsersService(ldap_client, tmp_settings)
        await svc.delete_user(User(login="alice"))
        oar_client.stop_job.assert_not_awaited()

    @pytest.mark.anyio
    async def test_suspended_and_resuming_jobs_deleted(
        self, tmp_settings, ldap_client, oar_client
    ):
        from app.services.user_jobs import PENDING_STATES
        from app.services.users_service import UsersService

        ldap_client.get_user.return_value = User(login="alice", email="a@x.org")
        oar_client.get_jobs_details.return_value = [
            _job(11, "Suspended"),
            _job(12, "Resuming"),
        ]
        svc = UsersService(ldap_client, tmp_settings)
        await svc.delete_user(User(login="alice"))
        assert set(PENDING_STATES.split(",")) == {
            "Waiting",
            "Hold",
            "toLaunch",
            "Launching",
            "Running",
            "Suspended",
            "Resuming",
        }
        assert oar_client.get_jobs_details.await_args.args[0] == PENDING_STATES
        assert [c.args for c in oar_client.stop_job.await_args_list] == [
            (11, "alice"),
            (12, "alice"),
        ]

    @pytest.mark.anyio
    async def test_refusal_by_oar_logged_with_its_reason(
        self, tmp_settings, ldap_client, caplog
    ):
        """OAR refusing the owner (unknown to it): logged, owner only, the
        OAR client having no admin credentials"""
        import logging

        import respx
        from httpx import Response

        from app.clients.oar_client import OarClient
        from app.services.users_service import UsersService

        tmp_settings.oar_api_url = "http://oar/oarapi"
        tmp_settings.oar_api_max_requests = 2
        ldap_client.get_user.return_value = User(login="alice", email="a@x.org")
        with patch("app.clients.oar_client.PostgresClient"):
            oar = OarClient(tmp_settings)
        oar.get_jobs_details = AsyncMock(return_value=[_job(11, "Running")])
        svc = UsersService(ldap_client, tmp_settings, oar_client=oar)
        with (
            respx.mock(assert_all_called=True) as router,
            caplog.at_level(logging.INFO, logger="app.services.user_jobs"),
        ):
            route = router.delete("http://oar/oarapi/jobs/11.json").mock(
                return_value=Response(403, text="unknown user alice")
            )
            await svc.delete_user(User(login="alice"), admin=True)
        assert route.call_count == 1
        assert route.calls[0].request.headers["X_REMOTE_IDENT"] == "alice"
        ldap_client.delete_user.assert_called_once()
        assert "Job 11 of alice NOT deleted as alice" in caplog.text
        assert "403" in caplog.text
