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
            assert is_optional_admin(_credentials(), ldap) is False
        assert "LDAP server down" in caplog.text
