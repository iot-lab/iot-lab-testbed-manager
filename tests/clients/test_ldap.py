# SPDX-FileCopyrightText: 2026 Inria
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Tests for LdapClient."""

from unittest.mock import MagicMock, patch

import pytest

from app.clients.ldap_client import LdapClient, LdapException
from app.schemas.user import User, UserState


@pytest.fixture
def ldap_settings():
    s = MagicMock()
    s.ldap_host = "localhost"
    s.ldap_user_web_dn = "cn=admin,dc=iot-lab,dc=info"
    s.ldap_user_web_password = "secret"
    s.ldap_people_dn = "ou=people,dc=iot-lab,dc=info"
    s.ldap_group_dn = "ou=groups,dc=iot-lab,dc=info"
    s.ldap_email_admin = "admin@iot-lab.info"
    s.ldap_user_home_path = "/home/"
    s.ldap_user_quota_nfs = "10G"
    s.ldap_user_gid_number = "2000"
    s.ldap_user_uid_number_min = 20000
    return s


def _make_conn(entries=None, result=None):
    conn = MagicMock()
    conn.entries = entries or []
    conn.result = result or {"description": "success"}
    conn.bind.return_value = True
    conn.add.return_value = True
    conn.modify.return_value = True
    conn.delete.return_value = True
    return conn


def _make_attr(value):
    a = MagicMock()
    if isinstance(value, list):
        a.value = value[0] if value else None
        a.values = value
    else:
        a.value = value
        a.values = [value] if value else []
    return a


class _LdapEntry:
    def __init__(self, dn: str, attrs: dict):
        self.entry_dn = dn
        self._attrs = attrs

    def __contains__(self, attr: str) -> bool:
        return attr in self._attrs

    def __getitem__(self, attr: str):
        return _make_attr(self._attrs[attr])


class TestLdapClientStatics:
    def test_convert_non_ascii(self):
        assert LdapClient.convert_non_ascii("Héllo") == "Hello"
        assert LdapClient.convert_non_ascii("ascii") == "ascii"

    def test_parse_timestamp_valid(self):
        result = LdapClient._parse_timestamp("20240101120000Z")
        assert result == "2024-01-01T12:00:00Z"

    def test_parse_timestamp_invalid_passthrough(self):
        result = LdapClient._parse_timestamp("not-a-date")
        assert result == "not-a-date"

    def test_hash_password_produces_ssha(self):
        h = LdapClient._hash_password("secret")
        assert h.startswith("{SSHA}")


class TestLdapClientBindUser:
    def test_bind_user_success(self, ldap_settings):
        client = LdapClient(ldap_settings)
        conn = MagicMock()
        conn.bind.return_value = True
        entry = MagicMock()
        shadow_attr = MagicMock()
        shadow_attr.value = "-1"
        entry.__getitem__ = lambda self, k: shadow_attr
        conn.entries = [entry]

        with (
            patch("app.clients.ldap_client.Server"),
            patch("app.clients.ldap_client.Connection", return_value=conn),
        ):
            client.bind_user("alice", "pass")

    def test_bind_user_wrong_password_raises(self, ldap_settings):
        client = LdapClient(ldap_settings)
        conn = MagicMock()
        conn.bind.return_value = False

        with (
            patch("app.clients.ldap_client.Server"),
            patch("app.clients.ldap_client.Connection", return_value=conn),
        ):
            with pytest.raises(LdapException, match="Authentication failed"):
                client.bind_user("alice", "wrong")

    def test_bind_user_empty_password_rejected_without_binding(self, ldap_settings):
        """An empty password is an anonymous bind on OpenLDAP: refuse it."""
        client = LdapClient(ldap_settings)
        with (
            patch("app.clients.ldap_client.Server"),
            patch("app.clients.ldap_client.Connection") as connection,
        ):
            with pytest.raises(LdapException, match="Authentication failed"):
                client.bind_user("alice", "")
            connection.assert_not_called()

    def test_bind_user_ldap3_error_is_an_authentication_failure(self, ldap_settings):
        import ldap3.core.exceptions

        client = LdapClient(ldap_settings)
        conn = MagicMock()
        conn.bind.side_effect = ldap3.core.exceptions.LDAPPasswordIsMandatoryError(
            "password is mandatory in simple bind"
        )
        with (
            patch("app.clients.ldap_client.Server"),
            patch("app.clients.ldap_client.Connection", return_value=conn),
        ):
            with pytest.raises(LdapException, match="Authentication failed"):
                client.bind_user("alice", "x")

    def test_bind_user_unreachable_server_is_unavailable(self, ldap_settings):
        """A down LDAP server must not look like a wrong password."""
        import ldap3.core.exceptions

        from app.clients.ldap_client import LdapUnavailableError

        client = LdapClient(ldap_settings)
        conn = MagicMock()
        conn.bind.side_effect = ldap3.core.exceptions.LDAPSocketOpenError(
            "socket connection error while opening: [Errno 111] Connection refused"
        )
        with (
            patch("app.clients.ldap_client.Server"),
            patch("app.clients.ldap_client.Connection", return_value=conn),
        ):
            with pytest.raises(LdapUnavailableError, match="Connection refused"):
                client.bind_user("alice", "x")

    def test_bind_user_inactive_account_raises(self, ldap_settings):
        client = LdapClient(ldap_settings)
        conn = MagicMock()
        conn.bind.return_value = True
        entry = MagicMock()
        shadow_attr = MagicMock()
        shadow_attr.value = "0"
        entry.__getitem__ = lambda self, k: shadow_attr
        conn.entries = [entry]

        with (
            patch("app.clients.ldap_client.Server"),
            patch("app.clients.ldap_client.Connection", return_value=conn),
        ):
            with pytest.raises(LdapException, match="inactive"):
                client.bind_user("alice", "pass")

    def test_bind_user_not_found_raises(self, ldap_settings):
        client = LdapClient(ldap_settings)
        conn = MagicMock()
        conn.bind.return_value = True
        conn.entries = []

        with (
            patch("app.clients.ldap_client.Server"),
            patch("app.clients.ldap_client.Connection", return_value=conn),
        ):
            with pytest.raises(LdapException, match="not found"):
                client.bind_user("alice", "pass")


class TestLdapClientGetUser:
    def _conn_for_user(self, login="alice", shadow="-1", groups=None):
        conn = _make_conn()
        user_entry = _LdapEntry(
            dn=f"uid={login},ou=people,dc=iot-lab,dc=info",
            attrs={
                "uid": login,
                "givenName": "Alice",
                "sn": "Smith",
                "mail": "alice@example.com",
                "ou": "INRIA",
                "l": "Grenoble",
                "st": "France",
                "description": "Research",
                "shadowExpire": shadow,
                "createTimestamp": "20240101120000Z",
                "employeeType": "Academic",
                "sshPublicKey": [],
            },
        )
        group_entry = _LdapEntry(
            dn="cn=testgroup,ou=groups,dc=iot-lab,dc=info",
            attrs={"cn": "testgroup", "memberUid": groups or []},
        )
        call_count = [0]

        def search_side_effect(*args, **kwargs):
            call_count[0] += 1
            if call_count[0] == 1:
                conn.entries = [user_entry]
                return
            # the group search filters on the member, as the server does
            ldap_filter = args[1]
            member = ldap_filter.removeprefix("(memberUid=").removesuffix(")")
            conn.entries = [group_entry] if member in (groups or []) else []

        conn.search = MagicMock(side_effect=search_side_effect)
        return conn

    def test_get_user_groups_searched_for_this_user_only(self, ldap_settings):
        client = LdapClient(ldap_settings)
        conn = self._conn_for_user("alice", shadow="-1", groups=["alice"])
        with patch.object(client, "_conn") as mock_ctx:
            mock_ctx.return_value.__enter__ = MagicMock(return_value=conn)
            mock_ctx.return_value.__exit__ = MagicMock(return_value=False)
            user = client.get_user("alice")
        assert user.groups == {"testgroup"}
        group_search = conn.search.call_args_list[1]
        assert group_search.args[1] == "(memberUid=alice)"
        assert group_search.kwargs["attributes"] == ["cn"]

    def test_user_groups_filter_escaped(self, ldap_settings):
        client = LdapClient(ldap_settings)
        conn = _make_conn()
        conn.entries = []
        client._user_groups(conn, "a*)(cn=*")
        assert conn.search.call_args.args[1] == r"(memberUid=a\2a\29\28cn=\2a)"

    def test_get_user_active(self, ldap_settings):
        client = LdapClient(ldap_settings)
        conn = self._conn_for_user("alice", shadow="-1")
        with patch.object(client, "_conn") as mock_ctx:
            mock_ctx.return_value.__enter__ = MagicMock(return_value=conn)
            mock_ctx.return_value.__exit__ = MagicMock(return_value=False)
            user = client.get_user("alice")
        assert user.login == "alice"
        assert user.status == UserState.active.value

    def test_get_uid_number(self, ldap_settings):
        client = LdapClient(ldap_settings)
        entry = MagicMock()
        entry.__getitem__.return_value.value = "20042"
        conn = MagicMock()
        conn.entries = [entry]
        with patch.object(client, "_conn") as mock_ctx:
            mock_ctx.return_value.__enter__ = MagicMock(return_value=conn)
            mock_ctx.return_value.__exit__ = MagicMock(return_value=False)
            assert client.get_uid_number("alice") == 20042
            conn.entries = []
            with pytest.raises(LdapException):
                client.get_uid_number("bob")

    def test_get_user_without_groups_has_empty_set(self, ldap_settings):
        """The webportal calls user.groups.includes() after login: the key
        must be present (an empty set) even for users without groups."""
        client = LdapClient(ldap_settings)
        conn = self._conn_for_user("alice", shadow="-1", groups=[])
        with patch.object(client, "_conn") as mock_ctx:
            mock_ctx.return_value.__enter__ = MagicMock(return_value=conn)
            mock_ctx.return_value.__exit__ = MagicMock(return_value=False)
            user = client.get_user("alice")
        assert user.groups == set()
        assert "groups" in user.model_dump(exclude_none=True)

    def test_get_user_inactive(self, ldap_settings):
        client = LdapClient(ldap_settings)
        conn = self._conn_for_user("alice", shadow="0")
        with patch.object(client, "_conn") as mock_ctx:
            mock_ctx.return_value.__enter__ = MagicMock(return_value=conn)
            mock_ctx.return_value.__exit__ = MagicMock(return_value=False)
            user = client.get_user("alice")
        assert user.status == UserState.inactive.value

    def test_get_user_not_found_raises(self, ldap_settings):
        client = LdapClient(ldap_settings)
        conn = _make_conn(entries=[])
        with patch.object(client, "_conn") as mock_ctx:
            mock_ctx.return_value.__enter__ = MagicMock(return_value=conn)
            mock_ctx.return_value.__exit__ = MagicMock(return_value=False)
            with pytest.raises(LdapException, match="not found"):
                client.get_user("nobody")


class TestLdapClientAddUser:
    def _make_ctx(self, *conns):
        it = iter(conns)
        ctx = MagicMock()
        ctx.__enter__ = MagicMock(side_effect=lambda: next(it))
        ctx.__exit__ = MagicMock(return_value=False)
        return ctx

    def test_add_user_calls_conn_add(self, ldap_settings):
        client = LdapClient(ldap_settings)
        uid_entry = _LdapEntry(
            dn="uid=x,ou=people,dc=iot-lab,dc=info",
            attrs={"uidNumber": "20001"},
        )
        uid_conn = _make_conn(entries=[uid_entry])
        add_conn = _make_conn()
        add_conn.add.return_value = True
        with patch.object(
            client,
            "_conn",
            side_effect=[self._make_ctx(uid_conn), self._make_ctx(add_conn)],
        ):
            user = User(
                login="newuser",
                firstName="New",
                lastName="User",
                email="new@example.com",
                status="active",
                organization="INRIA",
                city="Paris",
                country="France",
                category="Academic",
                motivations="Research",
            )
            client.add_user(user)

    def test_add_user_failure_raises(self, ldap_settings):
        client = LdapClient(ldap_settings)
        uid_conn = _make_conn(entries=[])
        fail_conn = _make_conn()
        fail_conn.add.return_value = False
        fail_conn.result = {"description": "Entry Already Exists"}
        with patch.object(
            client,
            "_conn",
            side_effect=[self._make_ctx(uid_conn), self._make_ctx(fail_conn)],
        ):
            with pytest.raises(LdapException, match="Failed to add"):
                user = User(login="x", firstName="X", lastName="Y", email="x@y.com")
                client.add_user(user)


class TestLdapClientModifyUser:
    def test_modify_user_calls_modify(self, ldap_settings):
        client = LdapClient(ldap_settings)
        conn = _make_conn()
        group_entry = MagicMock()

        def group_contains(attr):
            return attr in {"cn", "memberUid"}

        group_entry.__contains__ = group_contains

        def group_getitem(attr):
            if attr == "cn":
                return _make_attr("g1")
            if attr == "memberUid":
                return _make_attr(["alice"])
            return _make_attr(None)

        group_entry.__getitem__ = group_getitem
        conn.entries = [group_entry]
        with patch.object(client, "_conn") as mock_ctx:
            mock_ctx.return_value.__enter__ = MagicMock(return_value=conn)
            mock_ctx.return_value.__exit__ = MagicMock(return_value=False)
            user = User(login="alice", firstName="Alice2", status="active")
            client.modify_user(user)
        conn.modify.assert_called()

    def test_modify_user_failure_raises(self, ldap_settings):
        client = LdapClient(ldap_settings)
        conn = _make_conn()
        conn.modify.return_value = False
        conn.result = {"description": "No Such Object"}
        conn.entries = []
        with patch.object(client, "_conn") as mock_ctx:
            mock_ctx.return_value.__enter__ = MagicMock(return_value=conn)
            mock_ctx.return_value.__exit__ = MagicMock(return_value=False)
            with pytest.raises(LdapException, match="Failed to modify"):
                user = User(login="nobody", firstName="X")
                client.modify_user(user)


class TestLdapClientDeleteUser:
    def test_delete_user_admin_calls_conn_delete(self, ldap_settings):
        client = LdapClient(ldap_settings)
        conn = _make_conn()
        conn.entries = []
        with patch.object(client, "_conn") as mock_ctx:
            mock_ctx.return_value.__enter__ = MagicMock(return_value=conn)
            mock_ctx.return_value.__exit__ = MagicMock(return_value=False)
            client.delete_user(User(login="alice"), admin=True)
        conn.delete.assert_called_once()

    def test_delete_user_non_admin_deactivates(self, ldap_settings):
        client = LdapClient(ldap_settings)
        conn = _make_conn()
        conn.entries = []
        with (
            patch.object(client, "modify_user") as mock_modify,
            patch.object(client, "_conn") as mock_ctx,
        ):
            mock_ctx.return_value.__enter__ = MagicMock(return_value=conn)
            mock_ctx.return_value.__exit__ = MagicMock(return_value=False)
            user = User(login="alice", status="active")
            client.delete_user(user, admin=False)
        mock_modify.assert_called_once()
        assert user.status == UserState.inactive.value

    def test_delete_user_admin_failure_raises(self, ldap_settings):
        client = LdapClient(ldap_settings)
        conn = _make_conn()
        conn.delete.return_value = False
        conn.result = {"description": "No Such Object"}
        conn.entries = []
        with patch.object(client, "_conn") as mock_ctx:
            mock_ctx.return_value.__enter__ = MagicMock(return_value=conn)
            mock_ctx.return_value.__exit__ = MagicMock(return_value=False)
            with pytest.raises(LdapException, match="Failed to delete"):
                client.delete_user(User(login="alice"), admin=True)


class TestLdapClientGroups:
    def _group_conn(self, groups: dict[str, list[str]]):
        conn = _make_conn()
        conn.entries = [
            _LdapEntry(
                dn=f"cn={name},ou=groups,dc=iot-lab,dc=info",
                attrs={"cn": name, "memberUid": members},
            )
            for name, members in groups.items()
        ]
        return conn

    def test_get_groups(self, ldap_settings):
        client = LdapClient(ldap_settings)
        conn = self._group_conn({"g1": ["alice", "bob"], "g2": []})
        with patch.object(client, "_conn") as mock_ctx:
            mock_ctx.return_value.__enter__ = MagicMock(return_value=conn)
            mock_ctx.return_value.__exit__ = MagicMock(return_value=False)
            groups = client.get_groups()
        assert "g1" in {g.name for g in groups}

    def test_get_groups_excludes_reserved(self, ldap_settings):
        client = LdapClient(ldap_settings)
        conn = self._group_conn({"senslab": ["alice"], "g1": ["bob"]})
        with patch.object(client, "_conn") as mock_ctx:
            mock_ctx.return_value.__enter__ = MagicMock(return_value=conn)
            mock_ctx.return_value.__exit__ = MagicMock(return_value=False)
            groups = client.get_groups()
        assert "senslab" not in {g.name for g in groups}

    def test_is_user_admin_true(self, ldap_settings):
        client = LdapClient(ldap_settings)
        conn = self._group_conn({"admin": ["alice", "root"]})
        with patch.object(client, "_conn") as mock_ctx:
            mock_ctx.return_value.__enter__ = MagicMock(return_value=conn)
            mock_ctx.return_value.__exit__ = MagicMock(return_value=False)
            assert client.is_user_admin("alice") is True

    def test_is_user_admin_false(self, ldap_settings):
        client = LdapClient(ldap_settings)
        conn = self._group_conn({"admin": ["root"]})
        with patch.object(client, "_conn") as mock_ctx:
            mock_ctx.return_value.__enter__ = MagicMock(return_value=conn)
            mock_ctx.return_value.__exit__ = MagicMock(return_value=False)
            assert client.is_user_admin("alice") is False

    def test_add_group(self, ldap_settings):
        from app.schemas.user import Group

        client = LdapClient(ldap_settings)
        gid_entry = _LdapEntry(
            dn="cn=existing,ou=groups,dc=iot-lab,dc=info",
            attrs={"gidNumber": "3000"},
        )
        gid_conn = _make_conn(entries=[gid_entry])
        add_conn = _make_conn()
        add_conn.add.return_value = True
        ctx_calls = [0]

        def make_ctx():
            ctx_calls[0] += 1
            c = gid_conn if ctx_calls[0] == 1 else add_conn
            ctx = MagicMock()
            ctx.__enter__ = MagicMock(return_value=c)
            ctx.__exit__ = MagicMock(return_value=False)
            return ctx

        with patch.object(client, "_conn", side_effect=make_ctx):
            group = client.add_group(Group(name="newgroup"))
        assert group.name == "newgroup"

    def test_delete_group(self, ldap_settings):
        from app.schemas.user import Group

        client = LdapClient(ldap_settings)
        conn = _make_conn()
        with patch.object(client, "_conn") as mock_ctx:
            mock_ctx.return_value.__enter__ = MagicMock(return_value=conn)
            mock_ctx.return_value.__exit__ = MagicMock(return_value=False)
            client.delete_group(Group(name="g1"))
        conn.delete.assert_called_once()


class TestLdapClientLoginGeneration:
    def test_generate_login_long_lastname(self, ldap_settings):
        client = LdapClient(ldap_settings)
        conn = _make_conn(entries=[])
        with patch.object(client, "_conn") as mock_ctx:
            mock_ctx.return_value.__enter__ = MagicMock(return_value=conn)
            mock_ctx.return_value.__exit__ = MagicMock(return_value=False)
            login = client._generate_login("Alice", "Smith")
        assert login == "smith"

    def test_generate_login_short_lastname_3(self, ldap_settings):
        client = LdapClient(ldap_settings)
        conn = _make_conn(entries=[])
        with patch.object(client, "_conn") as mock_ctx:
            mock_ctx.return_value.__enter__ = MagicMock(return_value=conn)
            mock_ctx.return_value.__exit__ = MagicMock(return_value=False)
            login = client._generate_login("Alice", "Lee")
        assert login == "alee"

    def test_generate_login_too_short_raises(self, ldap_settings):
        client = LdapClient(ldap_settings)
        conn = _make_conn(entries=[])
        with patch.object(client, "_conn") as mock_ctx:
            mock_ctx.return_value.__enter__ = MagicMock(return_value=conn)
            mock_ctx.return_value.__exit__ = MagicMock(return_value=False)
            with pytest.raises(LdapException, match="too short"):
                client._generate_login("A", "X")

    def test_generate_login_collision_increments(self, ldap_settings):
        client = LdapClient(ldap_settings)
        conn = _make_conn()
        taken_entry = MagicMock()
        call_count = [0]

        def search_side(*a, **kw):
            call_count[0] += 1
            conn.entries = [taken_entry] if call_count[0] == 1 else []

        conn.search = MagicMock(side_effect=search_side)
        with patch.object(client, "_conn") as mock_ctx:
            mock_ctx.return_value.__enter__ = MagicMock(return_value=conn)
            mock_ctx.return_value.__exit__ = MagicMock(return_value=False)
            login = client._generate_login("Alice", "Smith")
        assert login == "asmith"


class TestLdapClientIsUserExist:
    def test_user_exists_by_email(self, ldap_settings):
        client = LdapClient(ldap_settings)
        conn = _make_conn()
        conn.entries = [
            _LdapEntry(
                dn="uid=alice,ou=people,dc=iot-lab,dc=info",
                attrs={
                    "mail": "alice@example.com",
                    "givenName": "Alice",
                    "sn": "Smith",
                },
            )
        ]
        with patch.object(client, "_conn") as mock_ctx:
            mock_ctx.return_value.__enter__ = MagicMock(return_value=conn)
            mock_ctx.return_value.__exit__ = MagicMock(return_value=False)
            result = client.is_user_exist("Other", "Name", "alice@example.com")
        assert result is True

    def test_user_not_exist(self, ldap_settings):
        client = LdapClient(ldap_settings)
        conn = _make_conn()
        conn.entries = [
            _LdapEntry(
                dn="uid=other,ou=people,dc=iot-lab,dc=info",
                attrs={
                    "mail": "other@example.com",
                    "givenName": "Other",
                    "sn": "Person",
                },
            )
        ]
        with patch.object(client, "_conn") as mock_ctx:
            mock_ctx.return_value.__enter__ = MagicMock(return_value=conn)
            mock_ctx.return_value.__exit__ = MagicMock(return_value=False)
            result = client.is_user_exist("Alice", "Smith", "alice@example.com")
        assert result is False


class TestLdapClientSshKeys:
    def test_get_user_ssh_key(self, ldap_settings):
        client = LdapClient(ldap_settings)
        conn = _make_conn()
        entry = MagicMock()
        ssh_attr = _make_attr(["ssh-rsa AAAA", "ssh-rsa BBBB"])
        entry.__getitem__ = lambda self, k: ssh_attr
        conn.entries = [entry]
        with patch.object(client, "_conn") as mock_ctx:
            mock_ctx.return_value.__enter__ = MagicMock(return_value=conn)
            mock_ctx.return_value.__exit__ = MagicMock(return_value=False)
            user = client.get_user_ssh_key("alice")
        assert user.sshkeys == ["ssh-rsa AAAA", "ssh-rsa BBBB"]

    def test_get_user_ssh_key_not_found_raises(self, ldap_settings):
        client = LdapClient(ldap_settings)
        conn = _make_conn(entries=[])
        with patch.object(client, "_conn") as mock_ctx:
            mock_ctx.return_value.__enter__ = MagicMock(return_value=conn)
            mock_ctx.return_value.__exit__ = MagicMock(return_value=False)
            with pytest.raises(LdapException):
                client.get_user_ssh_key("nobody")

    def test_modify_user_ssh_key(self, ldap_settings):
        client = LdapClient(ldap_settings)
        conn = _make_conn()
        with patch.object(client, "_conn") as mock_ctx:
            mock_ctx.return_value.__enter__ = MagicMock(return_value=conn)
            mock_ctx.return_value.__exit__ = MagicMock(return_value=False)
            client.modify_user_ssh_key(User(login="alice", sshkeys=["ssh-rsa AAAA"]))
        conn.modify.assert_called_once()


class TestLdapClientConn:
    def test_conn_context_manager(self, ldap_settings):
        """_conn body: creates Server+Connection, yields, keeps it bound."""
        client = LdapClient(ldap_settings)
        mock_conn = MagicMock()
        mock_conn.closed = False

        with (
            patch("app.clients.ldap_client.Server"),
            patch("app.clients.ldap_client.Connection", return_value=mock_conn),
        ):
            with client._conn() as conn:
                assert conn is mock_conn
        mock_conn.unbind.assert_not_called()


class TestLdapClientGetUserByEmail:
    def _group_conn(self):
        conn = _make_conn()
        conn.entries = []
        return conn

    def test_found_returns_user(self, ldap_settings):
        client = LdapClient(ldap_settings)
        user_entry = _LdapEntry(
            dn="uid=alice,ou=people,dc=iot-lab,dc=info",
            attrs={
                "uid": "alice",
                "givenName": "Alice",
                "sn": "Smith",
                "mail": "alice@example.com",
                "ou": "INRIA",
                "l": "Grenoble",
                "st": "France",
                "description": "",
                "shadowExpire": "-1",
                "createTimestamp": "20240101120000Z",
                "employeeType": "Academic",
                "sshPublicKey": ["ssh-rsa AAAA"],
            },
        )
        group_entry = _LdapEntry(
            dn="cn=g1,ou=groups,dc=iot-lab,dc=info",
            attrs={"cn": "g1", "memberUid": []},
        )
        call_count = [0]
        conn = _make_conn()

        def search_side(*a, **kw):
            call_count[0] += 1
            conn.entries = [user_entry] if call_count[0] == 1 else [group_entry]

        conn.search = MagicMock(side_effect=search_side)
        with patch.object(client, "_conn") as mock_ctx:
            mock_ctx.return_value.__enter__ = MagicMock(return_value=conn)
            mock_ctx.return_value.__exit__ = MagicMock(return_value=False)
            user = client.get_user_by_email("alice@example.com")
        assert user is not None
        assert user.login == "alice"
        assert user.sshkeys == ["ssh-rsa AAAA"]

    def test_not_found_returns_none(self, ldap_settings):
        client = LdapClient(ldap_settings)
        conn = _make_conn(entries=[])
        with patch.object(client, "_conn") as mock_ctx:
            mock_ctx.return_value.__enter__ = MagicMock(return_value=conn)
            mock_ctx.return_value.__exit__ = MagicMock(return_value=False)
            result = client.get_user_by_email("nobody@example.com")
        assert result is None


class TestLdapClientEscaping:
    def test_bind_dn_value_escaped(self, ldap_settings):
        client = LdapClient(ldap_settings)
        conn = MagicMock()
        conn.bind.return_value = False
        with (
            patch("app.clients.ldap_client.Server"),
            patch(
                "app.clients.ldap_client.Connection", return_value=conn
            ) as connection,
        ):
            with pytest.raises(LdapException):
                client.bind_user(" alice,ou=x ", "pass")
        dn = connection.call_args.kwargs["user"]
        assert dn == "uid=\\ alice\\,ou\\=x\\ ,ou=people,dc=iot-lab,dc=info"

    def test_email_filter_escaped(self, ldap_settings):
        """*@* must not match any user"""
        client = LdapClient(ldap_settings)
        conn = _make_conn(entries=[])
        with patch.object(client, "_conn") as mock_ctx:
            mock_ctx.return_value.__enter__ = MagicMock(return_value=conn)
            mock_ctx.return_value.__exit__ = MagicMock(return_value=False)
            assert client.resolve_login("*@*") == "*@*"
        search_filter = conn.search.call_args.args[1]
        assert search_filter == "(mail=\\2a@\\2a)"


class TestLdapClientResolveLogin:
    def test_non_email_returns_as_is(self, ldap_settings):
        client = LdapClient(ldap_settings)
        result = client.resolve_login("alice")
        assert result == "alice"

    def test_email_with_user_returns_login(self, ldap_settings):
        client = LdapClient(ldap_settings)
        with patch.object(
            client, "get_user_by_email", return_value=User(login="alice")
        ):
            result = client.resolve_login("alice@example.com")
        assert result == "alice"

    def test_email_not_found_returns_email(self, ldap_settings):
        client = LdapClient(ldap_settings)
        with patch.object(client, "get_user_by_email", return_value=None):
            result = client.resolve_login("ghost@example.com")
        assert result == "ghost@example.com"


class TestLdapClientGetUsers:
    def _user_entry(self, login="alice"):
        return _LdapEntry(
            dn=f"uid={login},ou=people,dc=iot-lab,dc=info",
            attrs={
                "uid": login,
                "givenName": "Alice",
                "sn": "Smith",
                "mail": f"{login}@example.com",
                "ou": "INRIA",
                "l": "Paris",
                "st": "France",
                "description": "",
                "shadowExpire": "-1",
                "createTimestamp": "20240101120000Z",
                "employeeType": "Academic",
                "sshPublicKey": [],
            },
        )

    def _group_conn(self, group_name, logins):
        conn = _make_conn()
        conn.entries = [
            _LdapEntry(
                dn=f"cn={group_name},ou=groups,dc=iot-lab,dc=info",
                attrs={"cn": group_name, "memberUid": logins},
            )
        ]
        return conn

    def test_get_all_users_no_filter(self, ldap_settings):
        client = LdapClient(ldap_settings)
        user_entry = self._user_entry("alice")
        group_entry = _LdapEntry(
            dn="cn=g1,ou=groups,dc=iot-lab,dc=info",
            attrs={"cn": "g1", "memberUid": []},
        )
        call_count = [0]
        conn = _make_conn()

        def search_side(*a, **kw):
            call_count[0] += 1
            # first call: users; second call (groups_by_login): groups
            conn.entries = [user_entry] if call_count[0] == 1 else [group_entry]

        conn.search = MagicMock(side_effect=search_side)
        with patch.object(client, "_conn") as mock_ctx:
            mock_ctx.return_value.__enter__ = MagicMock(return_value=conn)
            mock_ctx.return_value.__exit__ = MagicMock(return_value=False)
            users = client.get_users()
        assert len(users) == 1

    def test_get_users_with_status_filter(self, ldap_settings):
        client = LdapClient(ldap_settings)
        user_entry = self._user_entry("alice")
        group_entry = _LdapEntry(
            dn="cn=g1,ou=groups,dc=iot-lab,dc=info",
            attrs={"cn": "g1", "memberUid": []},
        )
        call_count = [0]
        conn = _make_conn()

        def search_side(*a, **kw):
            call_count[0] += 1
            conn.entries = [user_entry] if call_count[0] == 1 else [group_entry]

        conn.search = MagicMock(side_effect=search_side)
        with patch.object(client, "_conn") as mock_ctx:
            mock_ctx.return_value.__enter__ = MagicMock(return_value=conn)
            mock_ctx.return_value.__exit__ = MagicMock(return_value=False)
            users = client.get_users(status="active")
        assert all(u.status == "active" for u in users)

    def test_get_users_with_search_filter(self, ldap_settings):
        client = LdapClient(ldap_settings)
        user_entry = self._user_entry("alice")
        group_entry = _LdapEntry(
            dn="cn=g1,ou=groups,dc=iot-lab,dc=info",
            attrs={"cn": "g1", "memberUid": []},
        )
        call_count = [0]
        conn = _make_conn()

        def search_side(*a, **kw):
            call_count[0] += 1
            conn.entries = [user_entry] if call_count[0] == 1 else [group_entry]

        conn.search = MagicMock(side_effect=search_side)
        with patch.object(client, "_conn") as mock_ctx:
            mock_ctx.return_value.__enter__ = MagicMock(return_value=conn)
            mock_ctx.return_value.__exit__ = MagicMock(return_value=False)
            users = client.get_users(search="alice")
        assert len(users) == 1

    def test_get_users_by_group(self, ldap_settings):
        client = LdapClient(ldap_settings)
        group_conn = self._group_conn("g1", ["alice"])

        with (
            patch.object(client, "_conn") as mock_ctx,
            patch.object(client, "get_user") as mock_get_user,
        ):
            mock_ctx.return_value.__enter__ = MagicMock(return_value=group_conn)
            mock_ctx.return_value.__exit__ = MagicMock(return_value=False)
            mock_get_user.return_value = User(login="alice", status="active")
            users = client.get_users(group="g1")
        assert len(users) == 1

    def test_get_users_by_group_skips_ldap_errors(self, ldap_settings):
        client = LdapClient(ldap_settings)
        group_conn = self._group_conn("g1", ["ghost"])

        with (
            patch.object(client, "_conn") as mock_ctx,
            patch.object(client, "get_user", side_effect=LdapException("not found")),
        ):
            mock_ctx.return_value.__enter__ = MagicMock(return_value=group_conn)
            mock_ctx.return_value.__exit__ = MagicMock(return_value=False)
            users = client.get_users(group="g1")
        assert users == []

    def test_get_users_by_group_with_status_filter(self, ldap_settings):
        client = LdapClient(ldap_settings)
        group_conn = self._group_conn("g1", ["alice"])

        with (
            patch.object(client, "_conn") as mock_ctx,
            patch.object(client, "get_user") as mock_get_user,
        ):
            mock_ctx.return_value.__enter__ = MagicMock(return_value=group_conn)
            mock_ctx.return_value.__exit__ = MagicMock(return_value=False)
            mock_get_user.return_value = User(login="alice", status="inactive")
            users = client.get_users(group="g1", status="active")
        assert users == []

    def test_get_users_by_group_with_search_filter(self, ldap_settings):
        client = LdapClient(ldap_settings)
        group_conn = self._group_conn("g1", ["alice"])

        with (
            patch.object(client, "_conn") as mock_ctx,
            patch.object(client, "get_user") as mock_get_user,
        ):
            mock_ctx.return_value.__enter__ = MagicMock(return_value=group_conn)
            mock_ctx.return_value.__exit__ = MagicMock(return_value=False)
            mock_get_user.return_value = User(
                login="alice", email="alice@example.com", status="active"
            )
            users = client.get_users(group="g1", search="bob")
        assert users == []

    def test_skips_base_dn_entry(self, ldap_settings):
        """_get_all_users skips the base DN entry itself."""
        client = LdapClient(ldap_settings)
        base_entry = _LdapEntry(
            dn="ou=people,dc=iot-lab,dc=info",
            attrs={
                "uid": "",
                "givenName": "",
                "sn": "",
                "mail": "",
                "shadowExpire": "0",
                "createTimestamp": "",
                "sshPublicKey": [],
            },
        )
        group_entry = _LdapEntry(
            dn="cn=g1,ou=groups,dc=iot-lab,dc=info",
            attrs={"cn": "g1", "memberUid": []},
        )
        call_count = [0]
        conn = _make_conn()

        def search_side(*a, **kw):
            call_count[0] += 1
            conn.entries = [base_entry] if call_count[0] == 1 else [group_entry]

        conn.search = MagicMock(side_effect=search_side)
        with patch.object(client, "_conn") as mock_ctx:
            mock_ctx.return_value.__enter__ = MagicMock(return_value=conn)
            mock_ctx.return_value.__exit__ = MagicMock(return_value=False)
            users = client.get_users()
        assert users == []


class TestUserMatches:
    def test_matches_email(self):
        from app.clients.ldap_client import LdapClient

        user = User(login="alice", email="alice@example.com")
        assert LdapClient._user_matches(user, "alice") is True

    def test_no_match(self):
        from app.clients.ldap_client import LdapClient

        user = User(login="alice", email="alice@example.com")
        assert LdapClient._user_matches(user, "bob") is False

    def test_matches_login(self):
        from app.clients.ldap_client import LdapClient

        user = User(login="alicesmith")
        assert LdapClient._user_matches(user, "smith") is True


class TestLdapClientModifyUserAllFields:
    def test_modify_user_all_optional_fields(self, ldap_settings):
        """Covers lines 308-323.

        lastName, email, org, city, country, category, motivations, sshkeys.
        """
        client = LdapClient(ldap_settings)
        conn = _make_conn()
        conn.entries = []
        with patch.object(client, "_conn") as mock_ctx:
            mock_ctx.return_value.__enter__ = MagicMock(return_value=conn)
            mock_ctx.return_value.__exit__ = MagicMock(return_value=False)
            user = User(
                login="alice",
                lastName="Smith",
                email="alice@example.com",
                organization="INRIA",
                city="Grenoble",
                country="France",
                category="Academic",
                motivations="Research",
                sshkeys=["ssh-rsa AAAA"],
            )
            client.modify_user(user)
        conn.modify.assert_called()

    def test_modify_user_empty_sshkeys_uses_placeholder(self, ldap_settings):
        """sshkeys=[] should be replaced with [''] placeholder."""
        client = LdapClient(ldap_settings)
        conn = _make_conn()
        conn.entries = []
        with patch.object(client, "_conn") as mock_ctx:
            mock_ctx.return_value.__enter__ = MagicMock(return_value=conn)
            mock_ctx.return_value.__exit__ = MagicMock(return_value=False)
            client.modify_user(User(login="alice", sshkeys=[]))
        call_changes = conn.modify.call_args[0][1]
        assert call_changes["sshPublicKey"][0][1] == [""]

    def test_modify_user_add_groups(self, ldap_settings):
        """Lines 331-341: add_groups when user.groups has new groups."""
        client = LdapClient(ldap_settings)
        conn = _make_conn()
        # No existing groups for alice
        conn.entries = []
        with patch.object(client, "_conn") as mock_ctx:
            mock_ctx.return_value.__enter__ = MagicMock(return_value=conn)
            mock_ctx.return_value.__exit__ = MagicMock(return_value=False)
            user = User(login="alice", groups={"newgroup"})
            client.modify_user(user)
        # modify should be called for memberUid
        conn.modify.assert_called()

    def test_modify_user_remove_groups(self, ldap_settings):
        """Lines 331-341: del_groups when user has fewer groups than existing."""
        client = LdapClient(ldap_settings)
        conn = _make_conn()
        group_entry = _LdapEntry(
            dn="cn=oldgroup,ou=groups,dc=iot-lab,dc=info",
            attrs={"cn": "oldgroup", "memberUid": ["alice"]},
        )
        conn.entries = [group_entry]
        with patch.object(client, "_conn") as mock_ctx:
            mock_ctx.return_value.__enter__ = MagicMock(return_value=conn)
            mock_ctx.return_value.__exit__ = MagicMock(return_value=False)
            # Pass empty set → should remove from oldgroup
            user = User(login="alice", groups=set())
            client.modify_user(user)
        conn.modify.assert_called()


class TestLdapClientDeleteUserWithGroups:
    def test_delete_user_admin_removes_groups(self, ldap_settings):
        """Line 355: _modify_user_groups called when user belongs to groups."""
        client = LdapClient(ldap_settings)
        conn = _make_conn()
        group_entry = _LdapEntry(
            dn="cn=g1,ou=groups,dc=iot-lab,dc=info",
            attrs={"cn": "g1", "memberUid": ["alice"]},
        )
        conn.entries = [group_entry]
        with patch.object(client, "_conn") as mock_ctx:
            mock_ctx.return_value.__enter__ = MagicMock(return_value=conn)
            mock_ctx.return_value.__exit__ = MagicMock(return_value=False)
            client.delete_user(User(login="alice"), admin=True)
        # delete called for the user DN
        conn.delete.assert_called_once()
        # modify called to remove from group
        conn.modify.assert_called()


class TestLdapClientModifyPassword:
    def test_modify_password_success(self, ldap_settings):
        client = LdapClient(ldap_settings)
        # bind_user succeeds (conn.bind = True, shadow = -1)
        bind_conn = MagicMock()
        bind_conn.bind.return_value = True
        shadow_attr = MagicMock()
        shadow_attr.value = "-1"
        entry = MagicMock()
        entry.__getitem__ = lambda self, k: shadow_attr
        bind_conn.entries = [entry]

        modify_conn = _make_conn()

        with (
            patch("app.clients.ldap_client.Server"),
            patch("app.clients.ldap_client.Connection", return_value=bind_conn),
            patch.object(client, "_conn") as mock_ctx,
        ):
            mock_ctx.return_value.__enter__ = MagicMock(return_value=modify_conn)
            mock_ctx.return_value.__exit__ = MagicMock(return_value=False)
            user = User(login="alice", password="NewPass1!")
            client.modify_password(user, old_password="OldPass1!")
        modify_conn.modify.assert_called_once()

    def test_modify_password_failure_raises(self, ldap_settings):
        client = LdapClient(ldap_settings)
        bind_conn = MagicMock()
        bind_conn.bind.return_value = True
        shadow_attr = MagicMock()
        shadow_attr.value = "-1"
        entry = MagicMock()
        entry.__getitem__ = lambda self, k: shadow_attr
        bind_conn.entries = [entry]

        fail_conn = _make_conn()
        fail_conn.modify.return_value = False

        with (
            patch("app.clients.ldap_client.Server"),
            patch("app.clients.ldap_client.Connection", return_value=bind_conn),
            patch.object(client, "_conn") as mock_ctx,
        ):
            mock_ctx.return_value.__enter__ = MagicMock(return_value=fail_conn)
            mock_ctx.return_value.__exit__ = MagicMock(return_value=False)
            with pytest.raises(LdapException, match="Failed to change password"):
                client.modify_password(User(login="alice", password="New1!"), "Old1!")


class TestLdapClientSshKeyFailures:
    def test_modify_user_ssh_key_failure_raises(self, ldap_settings):
        client = LdapClient(ldap_settings)
        conn = _make_conn()
        conn.modify.return_value = False
        with patch.object(client, "_conn") as mock_ctx:
            mock_ctx.return_value.__enter__ = MagicMock(return_value=conn)
            mock_ctx.return_value.__exit__ = MagicMock(return_value=False)
            with pytest.raises(LdapException, match="Failed to update SSH keys"):
                client.modify_user_ssh_key(User(login="alice", sshkeys=[]))


class TestLdapClientGroupFailures:
    def test_add_group_with_users(self, ldap_settings):
        """Lines 476-481: validates each user when add_group has users."""
        from app.schemas.user import Group

        client = LdapClient(ldap_settings)

        gid_entry = _LdapEntry(
            dn="cn=existing,ou=groups,dc=iot-lab,dc=info",
            attrs={"gidNumber": "3000"},
        )
        gid_conn = _make_conn(entries=[gid_entry])
        add_conn = _make_conn()
        ctx_calls = [0]

        def make_ctx():
            ctx_calls[0] += 1
            c = gid_conn if ctx_calls[0] == 1 else add_conn
            ctx = MagicMock()
            ctx.__enter__ = MagicMock(return_value=c)
            ctx.__exit__ = MagicMock(return_value=False)
            return ctx

        with (
            patch.object(client, "_conn", side_effect=make_ctx),
            patch.object(client, "get_user", return_value=User(login="alice")),
        ):
            group = client.add_group(Group(name="newgroup", users=["alice"]))
        assert group.name == "newgroup"

    def test_add_group_with_unknown_user_raises(self, ldap_settings):
        """Lines 479-480: user not found → LdapException."""
        from app.schemas.user import Group

        client = LdapClient(ldap_settings)

        gid_entry = _LdapEntry(
            dn="cn=existing,ou=groups,dc=iot-lab,dc=info",
            attrs={"gidNumber": "3000"},
        )
        gid_conn = _make_conn(entries=[gid_entry])
        ctx_calls = [0]

        def make_ctx():
            ctx_calls[0] += 1
            ctx = MagicMock()
            ctx.__enter__ = MagicMock(return_value=gid_conn)
            ctx.__exit__ = MagicMock(return_value=False)
            return ctx

        with (
            patch.object(client, "_conn", side_effect=make_ctx),
            patch.object(client, "get_user", side_effect=LdapException("not found")),
        ):
            with pytest.raises(LdapException, match="User ghost not found"):
                client.add_group(Group(name="g", users=["ghost"]))

    def test_add_group_conn_add_failure_raises(self, ldap_settings):
        """Line 484: conn.add returns False."""
        from app.schemas.user import Group

        client = LdapClient(ldap_settings)

        gid_entry = _LdapEntry(
            dn="cn=existing,ou=groups,dc=iot-lab,dc=info",
            attrs={"gidNumber": "3000"},
        )
        gid_conn = _make_conn(entries=[gid_entry])
        fail_conn = _make_conn()
        fail_conn.add.return_value = False
        ctx_calls = [0]

        def make_ctx():
            ctx_calls[0] += 1
            c = gid_conn if ctx_calls[0] == 1 else fail_conn
            ctx = MagicMock()
            ctx.__enter__ = MagicMock(return_value=c)
            ctx.__exit__ = MagicMock(return_value=False)
            return ctx

        with patch.object(client, "_conn", side_effect=make_ctx):
            with pytest.raises(LdapException, match="Failed to add group"):
                client.add_group(Group(name="badgroup"))

    def test_delete_group_failure_raises(self, ldap_settings):
        """Line 491: conn.delete returns False."""
        from app.schemas.user import Group

        client = LdapClient(ldap_settings)
        conn = _make_conn()
        conn.delete.return_value = False
        with patch.object(client, "_conn") as mock_ctx:
            mock_ctx.return_value.__enter__ = MagicMock(return_value=conn)
            mock_ctx.return_value.__exit__ = MagicMock(return_value=False)
            with pytest.raises(LdapException, match="Failed to delete group"):
                client.delete_group(Group(name="g1"))


class TestLdapClientUidGidErrors:
    def test_get_next_uid_invalid_skipped(self, ldap_settings):
        """Lines 518-519: non-numeric uidNumber is silently skipped."""
        client = LdapClient(ldap_settings)
        bad_entry = _LdapEntry(
            dn="uid=x,ou=people,dc=iot-lab,dc=info",
            attrs={"uidNumber": "NOT_A_NUMBER"},
        )
        conn = _make_conn(entries=[bad_entry])
        with patch.object(client, "_conn") as mock_ctx:
            mock_ctx.return_value.__enter__ = MagicMock(return_value=conn)
            mock_ctx.return_value.__exit__ = MagicMock(return_value=False)
            uid = client._get_next_uid_number()
        assert uid == ldap_settings.ldap_user_uid_number_min

    def test_gid_number_max_invalid_skipped(self, ldap_settings):
        """Lines 535-536: non-numeric gidNumber is silently skipped."""
        client = LdapClient(ldap_settings)
        bad_entry = _LdapEntry(
            dn="cn=g,ou=groups,dc=iot-lab,dc=info",
            attrs={"gidNumber": "NOT_A_NUMBER"},
        )
        conn = _make_conn(entries=[bad_entry])
        with patch.object(client, "_conn") as mock_ctx:
            mock_ctx.return_value.__enter__ = MagicMock(return_value=conn)
            mock_ctx.return_value.__exit__ = MagicMock(return_value=False)
            gid = client._gid_number_max()
        assert gid == 0


class TestLdapClientLoginGenerationExtra:
    def test_generate_login_2char_lastname(self, ldap_settings):
        """Lines 579-580: last name has exactly 2 chars with 2+ char first name."""
        client = LdapClient(ldap_settings)
        conn = _make_conn(entries=[])
        with patch.object(client, "_conn") as mock_ctx:
            mock_ctx.return_value.__enter__ = MagicMock(return_value=conn)
            mock_ctx.return_value.__exit__ = MagicMock(return_value=False)
            login = client._generate_login("Alice", "Li")
        assert login == "alli"

    def test_generate_login_all_candidates_taken_raises(self, ldap_settings):
        """Line 599: every possible login is taken."""
        client = LdapClient(ldap_settings)
        conn = _make_conn()
        # Always return a taken entry so collision loop never finds a free slot
        conn.entries = [MagicMock()]
        with patch.object(client, "_conn") as mock_ctx:
            mock_ctx.return_value.__enter__ = MagicMock(return_value=conn)
            mock_ctx.return_value.__exit__ = MagicMock(return_value=False)
            with pytest.raises(LdapException, match="all candidates taken"):
                # "Li" -> last=2, first="a" -> base="ali",
                # only 1 candidate before exhaustion
                client._generate_login("Alice", "Smith")


class TestLdapClientAddUserGeneratesLogin:
    def test_add_user_without_login_generates_one(self, ldap_settings):
        """Line 253: login is generated when not provided.
        Call order: _generate_login → _get_next_uid_number → conn.add"""
        client = LdapClient(ldap_settings)
        uid_entry = _LdapEntry(
            dn="uid=x,ou=people,dc=iot-lab,dc=info",
            attrs={"uidNumber": "20001"},
        )
        # 1st call: _generate_login searches for collision
        # (returns empty -> no collision)
        login_search_conn = _make_conn(entries=[])
        # 2nd call: _get_next_uid_number
        uid_conn = _make_conn(entries=[uid_entry])
        # 3rd call: conn.add
        add_conn = _make_conn()
        add_conn.add.return_value = True
        ctx_calls = [0]

        def make_ctx():
            ctx_calls[0] += 1
            if ctx_calls[0] == 1:
                c = login_search_conn
            elif ctx_calls[0] == 2:
                c = uid_conn
            else:
                c = add_conn
            ctx = MagicMock()
            ctx.__enter__ = MagicMock(return_value=c)
            ctx.__exit__ = MagicMock(return_value=False)
            return ctx

        with patch.object(client, "_conn", side_effect=make_ctx):
            user = User(
                firstName="Alice",
                lastName="Smith",
                email="alice@example.com",
            )
            result = client.add_user(user)
        assert result.login is not None
        assert len(result.login) > 0


class TestLdapClientAddUserWithGroups:
    def test_add_user_with_groups(self, ldap_settings):
        """Line 295: user.groups is set → _modify_user_groups called."""
        client = LdapClient(ldap_settings)
        uid_entry = _LdapEntry(
            dn="uid=x,ou=people,dc=iot-lab,dc=info",
            attrs={"uidNumber": "20001"},
        )
        uid_conn = _make_conn(entries=[uid_entry])
        add_conn = _make_conn()
        add_conn.add.return_value = True
        ctx_calls = [0]

        def make_ctx():
            ctx_calls[0] += 1
            c = uid_conn if ctx_calls[0] == 1 else add_conn
            ctx = MagicMock()
            ctx.__enter__ = MagicMock(return_value=c)
            ctx.__exit__ = MagicMock(return_value=False)
            return ctx

        with patch.object(client, "_conn", side_effect=make_ctx):
            user = User(
                login="newuser",
                firstName="New",
                lastName="User",
                email="new@example.com",
                groups={"g1"},
            )
            client.add_user(user)
        # modify called for group membership
        add_conn.modify.assert_called()


class TestLdapClientResetPassword:
    def test_reset_password_success(self, ldap_settings):
        client = LdapClient(ldap_settings)
        found_user = User(login="alice", email="alice@example.com", status="active")
        with (
            patch.object(client, "get_user_by_email", return_value=found_user),
            patch.object(client, "_conn") as mock_ctx,
        ):
            conn = _make_conn()
            mock_ctx.return_value.__enter__ = MagicMock(return_value=conn)
            mock_ctx.return_value.__exit__ = MagicMock(return_value=False)
            result = client.reset_password(User(email="alice@example.com"))
        assert result.password is not None
        conn.modify.assert_called_once()

    def test_reset_password_user_not_found_raises(self, ldap_settings):
        client = LdapClient(ldap_settings)
        with patch.object(client, "get_user_by_email", return_value=None):
            with pytest.raises(LdapException, match="not found"):
                client.reset_password(User(email="ghost@example.com"))

    def test_reset_password_inactive_raises(self, ldap_settings):
        client = LdapClient(ldap_settings)
        inactive = User(login="alice", email="alice@example.com", status="inactive")
        with patch.object(client, "get_user_by_email", return_value=inactive):
            with pytest.raises(LdapException, match="inactive"):
                client.reset_password(User(email="alice@example.com"), force=False)

    def test_reset_password_force_inactive(self, ldap_settings):
        client = LdapClient(ldap_settings)
        inactive = User(login="alice", email="alice@example.com", status="inactive")
        with (
            patch.object(client, "get_user_by_email", return_value=inactive),
            patch.object(client, "_conn") as mock_ctx,
        ):
            conn = _make_conn()
            mock_ctx.return_value.__enter__ = MagicMock(return_value=conn)
            mock_ctx.return_value.__exit__ = MagicMock(return_value=False)
            result = client.reset_password(User(email="alice@example.com"), force=True)
        assert result.password is not None

    def test_reset_password_modify_failure_raises(self, ldap_settings):
        """Line 376 (raise in reset_password when conn.modify fails)."""
        client = LdapClient(ldap_settings)
        found = User(login="alice", email="alice@example.com", status="active")
        with (
            patch.object(client, "get_user_by_email", return_value=found),
            patch.object(client, "_conn") as mock_ctx,
        ):
            conn = _make_conn()
            conn.modify.return_value = False
            mock_ctx.return_value.__enter__ = MagicMock(return_value=conn)
            mock_ctx.return_value.__exit__ = MagicMock(return_value=False)
            with pytest.raises(LdapException, match="Failed to reset password"):
                client.reset_password(User(email="alice@example.com"))


class TestLdapClientResetLink:
    """Reading and replacing the userPassword for the reset links"""

    @staticmethod
    def _patched(client, conn):
        ctx = patch.object(client, "_conn")
        mock_ctx = ctx.start()
        mock_ctx.return_value.__enter__ = MagicMock(return_value=conn)
        mock_ctx.return_value.__exit__ = MagicMock(return_value=False)
        return ctx

    def test_reset_password_by_login(self, ldap_settings):
        client = LdapClient(ldap_settings)
        found = User(login="alice", email="alice@example.com", status="active")
        with (
            patch.object(client, "get_user", return_value=found) as get_user,
            patch.object(client, "get_user_by_email") as by_email,
            patch.object(client, "_conn") as mock_ctx,
        ):
            conn = _make_conn()
            mock_ctx.return_value.__enter__ = MagicMock(return_value=conn)
            mock_ctx.return_value.__exit__ = MagicMock(return_value=False)
            result = client.reset_password(User(login="alice"))
        get_user.assert_called_once_with("alice")
        by_email.assert_not_called()
        assert result.password

    def test_reset_password_unknown_login(self, ldap_settings):
        client = LdapClient(ldap_settings)
        with patch.object(client, "get_user", side_effect=LdapException("nope")):
            with pytest.raises(LdapException, match="not found"):
                client.reset_password(User(login="ghost"))

    def test_get_user_by_email_escapes_the_filter(self, ldap_settings):
        client = LdapClient(ldap_settings)
        conn = _make_conn()
        ctx = self._patched(client, conn)
        try:
            assert client.get_user_by_email("*)(uid=*") is None
        finally:
            ctx.stop()
        assert conn.search.call_args[0][1] == r"(mail=\2a\29\28uid=\2a)"

    def test_get_password_hashes(self, ldap_settings):
        client = LdapClient(ldap_settings)
        entry = _LdapEntry("uid=alice", {"userPassword": [b"{SSHA}b", "{SSHA}a"]})
        conn = _make_conn(entries=[entry])
        ctx = self._patched(client, conn)
        try:
            assert client.get_password_hashes("alice") == [b"{SSHA}a", b"{SSHA}b"]
        finally:
            ctx.stop()
        assert conn.search.call_args[1]["attributes"] == ["userPassword"]

    def test_get_password_hashes_none(self, ldap_settings):
        client = LdapClient(ldap_settings)
        conn = _make_conn(entries=[_LdapEntry("uid=alice", {})])
        ctx = self._patched(client, conn)
        try:
            assert client.get_password_hashes("alice") == []
        finally:
            ctx.stop()

    def test_get_password_hashes_unknown(self, ldap_settings):
        client = LdapClient(ldap_settings)
        ctx = self._patched(client, _make_conn())
        try:
            with pytest.raises(LdapException, match="not found"):
                client.get_password_hashes("ghost")
        finally:
            ctx.stop()

    def test_replace_password_deletes_old_adds_new(self, ldap_settings):
        from ldap3 import MODIFY_ADD, MODIFY_DELETE

        client = LdapClient(ldap_settings)
        conn = _make_conn()
        ctx = self._patched(client, conn)
        try:
            client.replace_password("alice", [b"{SSHA}old"], "Newpass1!xyz")
        finally:
            ctx.stop()
        dn, changes = conn.modify.call_args[0]
        assert dn == "uid=alice,ou=people,dc=iot-lab,dc=info"
        (op_del, old), (op_add, new) = changes["userPassword"]
        assert (op_del, old) == (MODIFY_DELETE, [b"{SSHA}old"])
        assert op_add == MODIFY_ADD
        assert new[0].startswith("{SSHA}")

    def test_replace_password_refused(self, ldap_settings):
        client = LdapClient(ldap_settings)
        conn = _make_conn()
        conn.modify.return_value = False
        ctx = self._patched(client, conn)
        try:
            with pytest.raises(LdapException, match="Failed to replace"):
                client.replace_password("alice", [b"{SSHA}old"], "Newpass1!xyz")
        finally:
            ctx.stop()

    def test_replace_password_without_old_value(self, ldap_settings):
        client = LdapClient(ldap_settings)
        with pytest.raises(LdapException, match="No password"):
            client.replace_password("alice", [], "Newpass1!xyz")


class TestConnectionPool:
    def _conn(self) -> MagicMock:
        conn = MagicMock()
        conn.closed = False
        return conn

    def test_admin_connection_kept_between_requests(self, ldap_settings):
        conn = self._conn()
        with (
            patch("app.clients.ldap_client.Server") as server,
            patch("app.clients.ldap_client.Connection", return_value=conn) as new,
        ):
            client = LdapClient(ldap_settings)
            with client._conn() as first:
                pass
            with LdapClient(ldap_settings)._conn() as second:
                pass
        assert first is second is conn
        new.assert_called_once()
        server.assert_called_once()
        conn.unbind.assert_not_called()

    def test_connection_closed_after_ldap_error(self, ldap_settings):
        import ldap3.core.exceptions

        first_conn, second_conn = self._conn(), self._conn()
        first_conn.unbind.side_effect = lambda: setattr(first_conn, "closed", True)
        with (
            patch("app.clients.ldap_client.Server"),
            patch(
                "app.clients.ldap_client.Connection",
                side_effect=[first_conn, second_conn],
            ),
        ):
            client = LdapClient(ldap_settings)
            with pytest.raises(ldap3.core.exceptions.LDAPSocketReceiveError):
                with client._conn():
                    raise ldap3.core.exceptions.LDAPSocketReceiveError("reset")
            with client._conn() as conn:
                pass
        first_conn.unbind.assert_called_once()
        assert conn is second_conn

    def test_connection_kept_after_application_error(self, ldap_settings):
        conn = self._conn()
        with (
            patch("app.clients.ldap_client.Server"),
            patch("app.clients.ldap_client.Connection", return_value=conn) as new,
        ):
            client = LdapClient(ldap_settings)
            with pytest.raises(LdapException):
                with client._conn():
                    raise LdapException("User bob not found")
            with client._conn():
                pass
        new.assert_called_once()

    def test_pool_size_bounded(self, ldap_settings):
        from app.clients.ldap_client import POOL_SIZE

        conns = [self._conn() for _ in range(POOL_SIZE + 1)]
        with (
            patch("app.clients.ldap_client.Server"),
            patch("app.clients.ldap_client.Connection", side_effect=conns),
        ):
            client = LdapClient(ldap_settings)
            managers = [client._conn() for _ in conns]
            for manager in managers:
                manager.__enter__()
            for manager in managers:
                manager.__exit__(None, None, None)
        assert sum(c.unbind.called for c in conns) == 1

    def test_idle_connection_checked_and_kept(self, ldap_settings, monkeypatch):
        monkeypatch.setattr("app.clients.ldap_client.IDLE_CHECK", 0.0)
        conn = self._conn()
        with (
            patch("app.clients.ldap_client.Server"),
            patch("app.clients.ldap_client.Connection", return_value=conn) as new,
        ):
            client = LdapClient(ldap_settings)
            with client._conn():
                pass
            with client._conn() as second:
                pass
        conn.extend.standard.who_am_i.assert_called_once()
        assert second is conn
        new.assert_called_once()

    def test_idle_connection_closed_by_server_replaced(
        self, ldap_settings, monkeypatch
    ):
        import ldap3.core.exceptions

        monkeypatch.setattr("app.clients.ldap_client.IDLE_CHECK", 0.0)
        dead, fresh = self._conn(), self._conn()
        dead.extend.standard.who_am_i.side_effect = (
            ldap3.core.exceptions.LDAPSessionTerminatedByServerError("closed")
        )
        with (
            patch("app.clients.ldap_client.Server"),
            patch("app.clients.ldap_client.Connection", side_effect=[dead, fresh]),
        ):
            client = LdapClient(ldap_settings)
            with client._conn():
                pass
            with client._conn() as conn:
                pass
        assert conn is fresh
        dead.unbind.assert_called_once()

    def test_unreachable_server_fails_at_once(self, ldap_settings):
        import ldap3.core.exceptions

        with (
            patch("app.clients.ldap_client.Server"),
            patch(
                "app.clients.ldap_client.Connection",
                side_effect=ldap3.core.exceptions.LDAPSocketOpenError("refused"),
            ),
        ):
            with pytest.raises(ldap3.core.exceptions.LDAPSocketOpenError):
                with LdapClient(ldap_settings)._conn():
                    pass
