# SPDX-FileCopyrightText: 2026 Inria
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Tests for the authentication dependencies."""

import logging
from unittest.mock import MagicMock

import ldap3.core.exceptions
import pytest
from fastapi import HTTPException
from fastapi.security import HTTPBasicCredentials

from app.clients.ldap_client import LdapException, LdapUnavailableError
from app.core.security import get_admin_user, get_current_user, is_optional_admin
from app.schemas.user import User


def _credentials(login: str = "alice") -> HTTPBasicCredentials:
    return HTTPBasicCredentials(username=login, password="secret")


def _ldap() -> MagicMock:
    ldap = MagicMock()
    ldap.resolve_login.side_effect = lambda login: login
    return ldap


class TestGetCurrentUser:
    def test_wrong_password_is_401_logged_at_info(self, caplog):
        ldap = _ldap()
        ldap.bind_user.side_effect = LdapException("Account alice is inactive")
        with caplog.at_level(logging.INFO, logger="app.core.security"):
            with pytest.raises(HTTPException) as info:
                get_current_user(_credentials(), ldap)
        assert info.value.status_code == 401
        assert "Account alice is inactive" in caplog.text

    def test_ldap_outage_is_503_logged_at_error(self, caplog):
        ldap = _ldap()
        ldap.bind_user.side_effect = LdapUnavailableError("LDAP server down")
        with caplog.at_level(logging.ERROR, logger="app.core.security"):
            with pytest.raises(HTTPException) as info:
                get_current_user(_credentials(), ldap)
        assert info.value.status_code == 503
        assert "LDAP server down" in caplog.text

    def test_ldap3_communication_error_is_503(self):
        ldap = _ldap()
        ldap.get_user.side_effect = ldap3.core.exceptions.LDAPSocketOpenError("x")
        with pytest.raises(HTTPException) as info:
            get_current_user(_credentials(), ldap)
        assert info.value.status_code == 503


class TestAuthCache:
    def test_success_is_reused_without_ldap(self):
        ldap = _ldap()
        ldap.get_user.return_value = User(login="alice")
        first = get_current_user(_credentials(), ldap)
        second = get_current_user(_credentials(), ldap)
        assert first is second
        assert ldap.bind_user.call_count == 1
        assert ldap.get_user.call_count == 1

    def test_other_password_goes_to_ldap(self):
        ldap = _ldap()
        ldap.get_user.return_value = User(login="alice")
        get_current_user(_credentials(), ldap)
        ldap.bind_user.side_effect = LdapException("Authentication failed")
        with pytest.raises(HTTPException) as info:
            get_current_user(
                HTTPBasicCredentials(username="alice", password="wrong"), ldap
            )
        assert info.value.status_code == 401
        assert ldap.bind_user.call_count == 2

    def test_failure_is_not_cached(self):
        ldap = _ldap()
        ldap.bind_user.side_effect = LdapException("Authentication failed")
        for _ in range(2):
            with pytest.raises(HTTPException):
                get_current_user(_credentials(), ldap)
        assert ldap.bind_user.call_count == 2

    def test_expired_entry_goes_to_ldap(self, monkeypatch):
        from app.core import auth_cache

        clock = [1000.0]
        monkeypatch.setattr(auth_cache.time, "monotonic", lambda: clock[0])
        ldap = _ldap()
        ldap.get_user.return_value = User(login="alice")
        get_current_user(_credentials(), ldap)
        clock[0] += auth_cache.DEFAULT_TTL_SECONDS
        get_current_user(_credentials(), ldap)
        assert ldap.bind_user.call_count == 2

    def test_admin_check_reused(self):
        ldap = _ldap()
        ldap.is_user_admin.return_value = True
        get_admin_user(User(login="alice"), ldap)
        get_admin_user(User(login="alice"), ldap)
        assert ldap.is_user_admin.call_count == 1

    def test_disabled_with_zero(self):
        from app.core.auth_cache import AuthCache

        cache = AuthCache(0)
        cache.put_user("alice", "secret", User(login="alice"))
        assert cache.get_user("alice", "secret") is None

    def test_bounded(self):
        from app.core.auth_cache import _TtlCache

        cache = _TtlCache(60, max_entries=2)
        for login in ("a", "b", "c"):
            cache.put((login,), True)
        assert cache.get(("a",)) is None
        assert cache.get(("c",)) is True


class TestGetAdminUser:
    def test_ldap_outage_is_503(self):
        ldap = _ldap()
        ldap.is_user_admin.side_effect = ldap3.core.exceptions.LDAPSocketOpenError("x")
        with pytest.raises(HTTPException) as info:
            get_admin_user(User(login="alice"), ldap)
        assert info.value.status_code == 503


class TestIsOptionalAdmin:
    def test_ldap_outage_is_logged_and_not_admin(self, caplog):
        ldap = _ldap()
        ldap.bind_user.side_effect = LdapUnavailableError("LDAP server down")
        with caplog.at_level(logging.ERROR, logger="app.core.security"):
            assert (
                is_optional_admin(
                    request=MagicMock(),
                    iotlab_session=None,
                    credentials=_credentials(),
                    bearer=None,
                    ldap_client=ldap,
                    settings=MagicMock(),
                    tokens=MagicMock(),
                )
                is False
            )
        assert "LDAP server down" in caplog.text
