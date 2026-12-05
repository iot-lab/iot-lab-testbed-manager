# SPDX-FileCopyrightText: 2026 Inria
# SPDX-License-Identifier: AGPL-3.0-or-later

import queue
import re
import threading
import time
import unicodedata
from collections.abc import Generator
from contextlib import contextmanager
from datetime import datetime

import ldap3
from ldap3 import MODIFY_ADD, MODIFY_DELETE, MODIFY_REPLACE, Connection, Server
from ldap3.utils.conv import escape_filter_chars
from ldap3.utils.dn import escape_rdn
from passlib.hash import ldap_salted_sha1

from app.core.config import Settings, get_settings
from app.schemas.user import Group, User, UserState

_LDAP_SHELL = "/bin/bash"
_LDAP_OBJECT_CLASSES = [
    "top",
    "person",
    "inetOrgPerson",
    "organizationalPerson",
    "posixAccount",
    "shadowAccount",
    "systemQuotas",
    "ldapPublicKey",
]
_RESERVED_GROUPS = {"senslab"}
MAX_USERS = 50000


class LdapException(Exception):
    pass


class LdapUnavailableError(LdapException):
    """The LDAP server could not be reached or did not answer in time."""


# ldap3 errors meaning that the server is down or unreachable, as opposed to
# refusing the request (bad credentials, missing entry)
LDAP_UNAVAILABLE_ERRORS = (
    ldap3.core.exceptions.LDAPCommunicationError,
    ldap3.core.exceptions.LDAPResponseTimeoutError,
)


# Admin connections kept bound between requests, by LDAP host and bind DN:
# a connection per request cost a DNS lookup, a TCP connection and a bind,
# a quarter of the testbed manager CPU under load. A connection is used by
# one thread at a time (ldap3 connections are not thread safe).
POOL_SIZE = 8
# A connection idle for longer is checked (one round trip) before use: the
# server may have closed it (LDAP restart)
IDLE_CHECK = 10.0
_pools: dict[tuple[str, str], queue.LifoQueue[tuple[Connection, float]]] = {}
# Servers by host: ldap3 keeps the resolved address of a server for 5 min
_servers: dict[str, Server] = {}
_lock = threading.Lock()


def _server(host: str) -> Server:
    with _lock:
        server = _servers.get(host)
        if server is None:
            server = Server(host, get_info=ldap3.NONE)
            _servers[host] = server
        return server


def _pool(host: str, dn: str) -> queue.LifoQueue[tuple[Connection, float]]:
    with _lock:
        return _pools.setdefault((host, dn), queue.LifoQueue())


def _alive(conn: Connection, idle: float) -> bool:
    if idle < IDLE_CHECK:
        return True
    try:
        conn.extend.standard.who_am_i()
    except ldap3.core.exceptions.LDAPException:
        return False
    return not conn.closed


def clear_pools() -> None:
    """Close the kept connections and forget the servers."""
    with _lock:
        pools = list(_pools.values())
        _pools.clear()
        _servers.clear()
    for pool in pools:
        while True:
            try:
                conn, _ = pool.get_nowait()
            except queue.Empty:
                break
            try:
                conn.unbind()
            except ldap3.core.exceptions.LDAPException:
                pass


class LdapClient:
    def __init__(self, settings: Settings | None = None) -> None:
        self._s = settings or get_settings()

    # ------------------------------------------------------------------
    # Connection helpers
    # ------------------------------------------------------------------

    @contextmanager
    def _conn(self) -> Generator[Connection, None, None]:
        """Yield an authenticated admin connection, kept from a previous
        request or new; kept again on exit, closed after an LDAP error."""
        pool = _pool(self._s.ldap_host, self._s.ldap_user_web_dn)
        conn = None
        while conn is None:
            try:
                kept, last_used = pool.get_nowait()
            except queue.Empty:
                conn = Connection(
                    _server(self._s.ldap_host),
                    user=self._s.ldap_user_web_dn,
                    password=self._s.ldap_user_web_password,
                    auto_bind=True,
                )
                break
            if _alive(kept, time.monotonic() - last_used):
                conn = kept
            else:
                try:
                    kept.unbind()
                except ldap3.core.exceptions.LDAPException:
                    pass
        try:
            yield conn
        except ldap3.core.exceptions.LDAPException:
            conn.unbind()
            raise
        finally:
            if not conn.closed:
                if pool.qsize() < POOL_SIZE:
                    pool.put((conn, time.monotonic()))
                else:
                    conn.unbind()

    # ------------------------------------------------------------------
    # Static helpers
    # ------------------------------------------------------------------

    @staticmethod
    def convert_non_ascii(s: str) -> str:
        normalized = unicodedata.normalize("NFD", s)
        return re.sub(r"[^\x00-\x7F]", "", normalized)

    @staticmethod
    def _hash_password(plain: str) -> str:
        return ldap_salted_sha1.hash(plain)

    @staticmethod
    def _parse_timestamp(ts: str) -> str:
        """Convert LDAP generalized time to ISO-8601."""
        try:
            dt = datetime.strptime(ts, "%Y%m%d%H%M%SZ")
            return dt.strftime("%Y-%m-%dT%H:%M:%SZ")
        except ValueError:
            return ts

    # ------------------------------------------------------------------
    # Auth
    # ------------------------------------------------------------------

    def bind_user(self, login: str, password: str) -> None:
        """Verify credentials and reject inactive accounts."""
        # An empty password would be an anonymous bind, which OpenLDAP
        # accepts: never let it through as an authentication.
        if not login or not password:
            raise LdapException(f"Authentication failed for {login}")
        dn = f"uid={escape_rdn(login)},{self._s.ldap_people_dn}"
        server = _server(self._s.ldap_host)
        conn = Connection(server, user=dn, password=password, auto_bind=False)
        try:
            bound = conn.bind()
        except LDAP_UNAVAILABLE_ERRORS as exc:
            raise LdapUnavailableError(
                f"LDAP server {self._s.ldap_host} unavailable: {exc}"
            ) from exc
        except ldap3.core.exceptions.LDAPException as exc:
            raise LdapException(f"Authentication failed for {login}") from exc
        if not bound:
            raise LdapException(f"Authentication failed for {login}")
        try:
            conn.search(dn, "(objectClass=*)", attributes=["shadowExpire"])
            if not conn.entries:
                raise LdapException(f"User {login} not found")
            shadow = str(conn.entries[0]["shadowExpire"].value)
            if shadow == "0":
                raise LdapException(f"Account {login} is inactive")
        finally:
            conn.unbind()

    def get_user_by_email(self, email: str) -> User | None:
        with self._conn() as conn:
            conn.search(
                self._s.ldap_people_dn,
                f"(mail={escape_filter_chars(email)})",
                attributes=self._user_attrs(),
            )
            for entry in conn.entries:
                return self._entry_to_user(entry, conn)
        return None

    def resolve_login(self, identifier: str) -> str:
        """Return the login for an identifier that may be a login or an email."""
        if "@" in identifier:
            user = self.get_user_by_email(identifier)
            if user and user.login:
                return user.login
        return identifier

    # ------------------------------------------------------------------
    # User CRUD
    # ------------------------------------------------------------------

    @staticmethod
    def _user_attrs() -> list[str]:
        return [
            "st",
            "l",
            "ou",
            "description",
            "uid",
            "sshPublicKey",
            "mail",
            "givenName",
            "sn",
            "shadowExpire",
            "createTimestamp",
            "employeeType",
        ]

    def _entry_to_user(
        self,
        entry: ldap3.Entry,
        conn: Connection,
        groups_by_login: dict[str, list[str]] | None = None,
    ) -> User:
        """User of an LDAP entry; its groups from groups_by_login when
        given (listings: one groups map for all the users), else searched
        for this user alone."""

        def val(attr: str) -> str | None:
            a = entry[attr] if attr in entry else None
            return str(a.value) if a and a.value else None

        login = val("uid") or ""
        shadow = val("shadowExpire") or "0"
        status = UserState.active.value if shadow == "-1" else UserState.inactive.value
        created_raw = val("createTimestamp") or ""
        created = self._parse_timestamp(created_raw)

        # ssh keys — multi-value attribute
        ssh_attr = entry["sshPublicKey"] if "sshPublicKey" in entry else None
        ssh_keys: list[str] = []
        if ssh_attr and ssh_attr.values:
            ssh_keys = [str(v) for v in ssh_attr.values if str(v)]

        # secondary groups
        if groups_by_login is None:
            user_groups = self._user_groups(conn, login)
        else:
            user_groups = set(groups_by_login.get(login, []))

        return User(
            firstName=val("givenName"),
            lastName=val("sn"),
            email=val("mail"),
            organization=val("ou"),
            city=val("l"),
            country=val("st"),
            login=login,
            sshkeys=ssh_keys or None,
            motivations=val("description"),
            status=status,
            created=created,
            category=val("employeeType"),
            # Always a set, possibly empty: the webportal reads
            # user.groups.includes("admin") right after login (Java returned
            # an empty set for users without secondary groups).
            groups=user_groups,
        )

    def get_user(self, login: str) -> User:
        dn = f"uid={login},{self._s.ldap_people_dn}"
        with self._conn() as conn:
            conn.search(dn, "(objectClass=*)", attributes=self._user_attrs())
            if not conn.entries:
                raise LdapException(f"User {login} not found")
            return self._entry_to_user(conn.entries[0], conn)

    def get_uid_number(self, login: str) -> int:
        """uidNumber of a user, the tenant of its streamed measures"""
        dn = f"uid={login},{self._s.ldap_people_dn}"
        with self._conn() as conn:
            conn.search(dn, "(objectClass=*)", attributes=["uidNumber"])
            if not conn.entries:
                raise LdapException(f"User {login} not found")
            return int(str(conn.entries[0]["uidNumber"].value))

    def get_users(
        self,
        status: str | None = None,
        group: str | None = None,
        search: str | None = None,
    ) -> list[User]:
        with self._conn() as conn:
            if group:
                groups_map = self._get_groups_map(conn)
                logins = groups_map.get(group, [])
                users = []
                for login in logins:
                    try:
                        user = self.get_user(login)
                        if status and user.status != status:
                            continue
                        if search and not self._user_matches(user, search):
                            continue
                        users.append(user)
                    except LdapException:
                        pass
                return users
            return self._get_all_users(conn, status, search)

    def _get_all_users(
        self, conn: Connection, status: str | None, search: str | None
    ) -> list[User]:
        f_parts = ["(&"]
        if status:
            f_parts.append(
                "(shadowExpire=-1)"
                if status == UserState.active.value
                else "(shadowExpire=0)"
            )
        if search:
            f_parts.append(
                f"(|(mail=*{search}*)(givenName=*{search}*)(sn=*{search}*)"
                f"(uid=*{search}*)(ou=*{search}*))"
            )
        else:
            f_parts.append("(uid=*)")
        f_parts.append(")")
        ldap_filter = "".join(f_parts)
        conn.search(
            self._s.ldap_people_dn,
            ldap_filter,
            attributes=self._user_attrs(),
            size_limit=MAX_USERS,
        )
        entries = [e for e in conn.entries if e.entry_dn != self._s.ldap_people_dn]
        groups_by_login = self._groups_by_login(conn)
        return [self._entry_to_user(entry, conn, groups_by_login) for entry in entries]

    @staticmethod
    def _user_matches(user: User, search: str) -> bool:
        fields = [
            user.email,
            user.lastName,
            user.firstName,
            user.login,
            user.organization,
        ]
        return any(f and search in f for f in fields)

    def add_user(self, user: User) -> User:
        if not user.login:
            user.login = self._generate_login(
                self.convert_non_ascii(user.firstName or ""),
                self.convert_non_ascii(user.lastName or ""),
            )
        plain_password = user.password
        if not plain_password:
            from app.utils.passwords import generate_password

            plain_password = generate_password()
            user.password = plain_password
        hashed = self._hash_password(plain_password)
        shadow = "-1" if user.is_active else "0"
        ssh_keys = user.sshkeys or [""]
        uid_number = self._get_next_uid_number()
        dn = f"uid={user.login},{self._s.ldap_people_dn}"
        full_name = f"{user.firstName or ''} {user.lastName or ''}".strip()
        attrs = {
            "cn": full_name,
            "gecos": self.convert_non_ascii(full_name),
            "givenName": user.firstName or "",
            "loginShell": _LDAP_SHELL,
            "sn": user.lastName or "",
            "mail": user.email or "",
            "homeDirectory": f"{self._s.ldap_user_home_path}{user.login}",
            "quota": self._s.ldap_user_quota_nfs,
            "gidNumber": self._s.ldap_user_gid_number,
            "sshPublicKey": ssh_keys,
            "userPassword": hashed,
            "uid": user.login,
            "shadowExpire": shadow,
            "ou": user.organization or "",
            "l": user.city or "",
            "st": user.country or "",
            "description": user.motivations or "",
            "employeeType": user.category or "",
            "objectClass": _LDAP_OBJECT_CLASSES,
            "uidNumber": str(uid_number),
        }
        with self._conn() as conn:
            if not conn.add(dn, attributes=attrs):
                raise LdapException(f"Failed to add user {user.login}: {conn.result}")
            if user.groups:
                self._modify_user_groups(conn, user.login, user.groups, MODIFY_ADD)
        return user

    def modify_user(self, user: User) -> None:
        dn = f"uid={user.login},{self._s.ldap_people_dn}"
        changes: dict[str, list] = {}
        if user.status is not None:
            changes["shadowExpire"] = [
                (MODIFY_REPLACE, ["-1" if user.is_active else "0"])
            ]
        if user.firstName is not None:
            changes["givenName"] = [(MODIFY_REPLACE, [user.firstName])]
        if user.lastName is not None:
            changes["sn"] = [(MODIFY_REPLACE, [user.lastName])]
        if user.email is not None:
            changes["mail"] = [(MODIFY_REPLACE, [user.email])]
        if user.organization is not None:
            changes["ou"] = [(MODIFY_REPLACE, [user.organization])]
        if user.city is not None:
            changes["l"] = [(MODIFY_REPLACE, [user.city])]
        if user.country is not None:
            changes["st"] = [(MODIFY_REPLACE, [user.country])]
        if user.category is not None:
            changes["employeeType"] = [(MODIFY_REPLACE, [user.category])]
        if user.motivations is not None:
            changes["description"] = [(MODIFY_REPLACE, [user.motivations])]
        if user.sshkeys is not None:
            keys = user.sshkeys if user.sshkeys else [""]
            changes["sshPublicKey"] = [(MODIFY_REPLACE, keys)]
        with self._conn() as conn:
            if changes:
                if not conn.modify(dn, changes):
                    raise LdapException(
                        f"Failed to modify user {user.login}: {conn.result}"
                    )
            if user.groups is not None:
                existing_groups = set(
                    self._groups_by_login(conn).get(user.login or "", [])
                )
                add_groups = user.groups - existing_groups
                del_groups = existing_groups - user.groups
                if add_groups:
                    self._modify_user_groups(
                        conn, user.login or "", add_groups, MODIFY_ADD
                    )
                if del_groups:
                    self._modify_user_groups(
                        conn, user.login or "", del_groups, MODIFY_DELETE
                    )

    def delete_user(self, user: User, admin: bool = False) -> None:
        if admin:
            dn = f"uid={user.login},{self._s.ldap_people_dn}"
            with self._conn() as conn:
                groups = set(self._groups_by_login(conn).get(user.login or "", []))
                if not conn.delete(dn):
                    raise LdapException(
                        f"Failed to delete user {user.login}: {conn.result}"
                    )
                if groups:
                    self._modify_user_groups(
                        conn, user.login or "", groups, MODIFY_DELETE
                    )
        else:
            user.status = UserState.inactive.value
            self.modify_user(user)

    def reset_password(self, user: User, force: bool = False) -> User:
        """Replace the password of an account by a generated one, returned
        in the user; the account by its login, else by its email."""
        if user.login:
            try:
                found: User | None = self.get_user(user.login)
            except LdapException:
                found = None
        else:
            found = self.get_user_by_email(user.email or "")
        if not found or (not force and not found.is_active):
            raise LdapException("Reset password error: user not found or inactive")
        from app.utils.passwords import generate_password

        new_plain = generate_password()
        found.password = new_plain
        dn = f"uid={found.login},{self._s.ldap_people_dn}"
        with self._conn() as conn:
            if not conn.modify(
                dn,
                {"userPassword": [(MODIFY_REPLACE, [self._hash_password(new_plain)])]},
            ):
                raise LdapException(f"Failed to reset password: {conn.result}")
        return found

    def get_password_hashes(self, login: str) -> list[bytes]:
        """Values of the userPassword of an account, as stored (hashed)"""
        dn = f"uid={login},{self._s.ldap_people_dn}"
        with self._conn() as conn:
            conn.search(dn, "(objectClass=*)", attributes=["userPassword"])
            if not conn.entries:
                raise LdapException(f"User {login} not found")
            entry = conn.entries[0]
            attr = entry["userPassword"] if "userPassword" in entry else None
            values = attr.values if attr is not None and attr.values else []
        return sorted(v if isinstance(v, bytes) else str(v).encode() for v in values)

    def replace_password(
        self, login: str, old_hashes: list[bytes], new_password: str
    ) -> None:
        """Set the password of an account if its userPassword still holds
        `old_hashes`: the old values are deleted and the new one added in one
        modify, which LDAP refuses when a value is gone (password changed
        meanwhile)."""
        if not old_hashes:
            raise LdapException(f"No password to replace for {login}")
        dn = f"uid={login},{self._s.ldap_people_dn}"
        with self._conn() as conn:
            if not conn.modify(
                dn,
                {
                    "userPassword": [
                        (MODIFY_DELETE, list(old_hashes)),
                        (MODIFY_ADD, [self._hash_password(new_password)]),
                    ]
                },
            ):
                raise LdapException(f"Failed to replace password: {conn.result}")

    def modify_password(self, user: User, old_password: str) -> None:
        self.bind_user(user.login or "", old_password)
        dn = f"uid={user.login},{self._s.ldap_people_dn}"
        with self._conn() as conn:
            if not conn.modify(
                dn,
                {
                    "userPassword": [
                        (MODIFY_REPLACE, [self._hash_password(user.password or "")])
                    ]
                },
            ):
                raise LdapException(f"Failed to change password: {conn.result}")

    # ------------------------------------------------------------------
    # SSH keys
    # ------------------------------------------------------------------

    def get_user_ssh_key(self, login: str) -> User:
        dn = f"uid={login},{self._s.ldap_people_dn}"
        with self._conn() as conn:
            conn.search(dn, "(objectClass=*)", attributes=["sshPublicKey"])
            if not conn.entries:
                raise LdapException(f"User {login} not found")
            ssh_attr = conn.entries[0]["sshPublicKey"]
            keys = (
                [str(v) for v in ssh_attr.values if str(v)] if ssh_attr.values else []
            )
            return User(login=login, sshkeys=keys or None)

    def modify_user_ssh_key(self, user: User) -> None:
        keys = user.sshkeys if user.sshkeys else [""]
        dn = f"uid={user.login},{self._s.ldap_people_dn}"
        with self._conn() as conn:
            if not conn.modify(dn, {"sshPublicKey": [(MODIFY_REPLACE, keys)]}):
                raise LdapException(f"Failed to update SSH keys: {conn.result}")

    # ------------------------------------------------------------------
    # Group operations
    # ------------------------------------------------------------------

    def _get_groups_map(self, conn: Connection) -> dict[str, list[str]]:
        """Return {group_name: [login, ...]} excluding reserved groups."""
        conn.search(
            self._s.ldap_group_dn,
            "(cn=*)",
            attributes=["cn", "memberUid"],
        )
        groups: dict[str, list[str]] = {}
        for entry in conn.entries:
            name = str(entry["cn"].value)
            if any(r in name for r in _RESERVED_GROUPS):
                continue
            member_attr = entry["memberUid"] if "memberUid" in entry else None
            if member_attr and member_attr.values:
                groups[name] = [str(v) for v in member_attr.values if str(v)]
            else:
                groups[name] = []
        return groups

    def _user_groups(self, conn: Connection, login: str) -> set[str]:
        """Secondary groups of one user: the groups listing them, without
        loading every group and its members (done on each authentication
        before: thousands of members in the training groups)."""
        conn.search(
            self._s.ldap_group_dn,
            f"(memberUid={escape_filter_chars(login)})",
            attributes=["cn"],
        )
        return {
            name
            for name in (str(entry["cn"].value) for entry in conn.entries)
            if not any(r in name for r in _RESERVED_GROUPS)
        }

    def _groups_by_login(self, conn: Connection) -> dict[str, list[str]]:
        """Return {login: [group_name, ...]}."""
        groups_map = self._get_groups_map(conn)
        result: dict[str, list[str]] = {}
        for group, logins in groups_map.items():
            for login in logins:
                result.setdefault(login, []).append(group)
        return result

    def get_groups(self) -> list[Group]:
        with self._conn() as conn:
            groups_map = self._get_groups_map(conn)
        return [Group(name=name, users=users) for name, users in groups_map.items()]

    def is_user_admin(self, login: str) -> bool:
        with self._conn() as conn:
            conn.search(
                self._s.ldap_group_dn,
                "(cn=admin)",
                attributes=["memberUid"],
            )
            for entry in conn.entries:
                member_attr = entry["memberUid"] if "memberUid" in entry else None
                if member_attr and member_attr.values:
                    if login in [str(v) for v in member_attr.values]:
                        return True
        return False

    def add_group(self, group: Group) -> Group:
        gid = self._gid_number_max() + 1
        dn = f"cn={group.name},{self._s.ldap_group_dn}"
        attrs: dict = {
            "cn": group.name,
            "gidNumber": str(gid),
            "objectClass": ["top", "posixGroup"],
        }
        if group.users:
            for login in group.users:
                try:
                    self.get_user(login)
                except LdapException:
                    raise LdapException(f"User {login} not found")
            attrs["memberUid"] = group.users
        with self._conn() as conn:
            if not conn.add(dn, attributes=attrs):
                raise LdapException(f"Failed to add group {group.name}: {conn.result}")
        return group

    def delete_group(self, group: Group) -> None:
        dn = f"cn={group.name},{self._s.ldap_group_dn}"
        with self._conn() as conn:
            if not conn.delete(dn):
                raise LdapException(
                    f"Failed to delete group {group.name}: {conn.result}"
                )

    def _modify_user_groups(
        self, conn: Connection, login: str, groups: set[str], op: int
    ) -> None:
        for group in groups:
            dn = f"cn={group},{self._s.ldap_group_dn}"
            conn.modify(dn, {"memberUid": [(op, [login])]})

    # ------------------------------------------------------------------
    # UID / GID counters
    # ------------------------------------------------------------------

    def _get_next_uid_number(self) -> int:
        with self._conn() as conn:
            conn.search(
                self._s.ldap_people_dn,
                "(uidNumber=*)",
                attributes=["uidNumber"],
                size_limit=MAX_USERS,
            )
            uids = []
            for entry in conn.entries:
                try:
                    uids.append(int(str(entry["uidNumber"].value)))
                except (ValueError, TypeError):
                    pass
        if not uids:
            return self._s.ldap_user_uid_number_min
        return max(uids) + 1

    def _gid_number_max(self) -> int:
        with self._conn() as conn:
            conn.search(
                self._s.ldap_group_dn,
                "(gidNumber=*)",
                attributes=["gidNumber"],
            )
            gids = []
            for entry in conn.entries:
                try:
                    gids.append(int(str(entry["gidNumber"].value)))
                except (ValueError, TypeError):
                    pass
        return max(gids) if gids else 0

    # ------------------------------------------------------------------
    # Existence checks
    # ------------------------------------------------------------------

    def is_user_exist(self, first_name: str, last_name: str, email: str) -> bool:
        with self._conn() as conn:
            conn.search(
                self._s.ldap_people_dn,
                "(uid=*)",
                attributes=["mail", "givenName", "sn"],
                size_limit=MAX_USERS,
            )
            for entry in conn.entries:
                ldap_email = str(entry["mail"].value) if "mail" in entry else ""
                ldap_first = (
                    str(entry["givenName"].value) if "givenName" in entry else ""
                )
                ldap_last = str(entry["sn"].value) if "sn" in entry else ""
                if (ldap_first == first_name and ldap_last == last_name) or (
                    ldap_email == email and email != self._s.ldap_email_admin
                ):
                    return True
        return False

    # ------------------------------------------------------------------
    # Login generation
    # ------------------------------------------------------------------

    def _generate_login(self, first_name: str, last_name: str) -> str:
        first = re.sub(r"[ \-_]", "", first_name.lower())
        last = re.sub(r"[ \-_]", "", last_name.lower())
        max_char = 8

        if len(last) >= 4:
            base = last[:max_char]
            index = 0
        elif len(last) == 3:
            base = first[:1] + last
            index = 1
        elif len(last) == 2 and len(first) >= 2:
            base = first[:2] + last
            index = 2
        else:
            raise LdapException("Login generation error: name too short")

        with self._conn() as conn:
            login = base
            while True:
                conn.search(
                    self._s.ldap_people_dn,
                    f"(uid={login})",
                    attributes=["uid"],
                )
                if not conn.entries:
                    return login
                index += 1
                if index <= len(first) and index < 9:
                    candidate = first[:index] + last
                    login = candidate[:max_char]
                else:
                    raise LdapException("Login generation error: all candidates taken")
