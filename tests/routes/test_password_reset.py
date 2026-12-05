# SPDX-FileCopyrightText: 2026 Inria
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Password reset in two steps: a link mailed on request, the new password
set on confirmation; and the admin reset. The LDAP server and the mailer
are fakes."""

import time
from collections.abc import Iterator
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch
from urllib.parse import parse_qs, urlsplit

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient

from app.clients.ldap_client import LdapException
from app.core.config import Settings, get_settings
from app.core.deps import get_ldap_client, get_users_service
from app.core.rate_limit import RateLimit, clear_reset_limits
from app.core.security import get_admin_user, get_current_user
from app.main import app
from app.routers.users import RESET_REQUESTED
from app.schemas.user import User
from app.services.users_service import RESET_LINK_SECONDS, UsersService, reset_code

# Password of the LDAP service account, the key of the codes derives from it
SECRET = "ldap-service-password"
NEW_PASSWORD = "Newpass1!xyz"
_ADMIN = User(login="admin", email="admin@b.com", status="active")
_USER = User(login="bob", email="bob@b.com", status="active")


class FakeLdap:
    """Accounts with their userPassword values; records the writes"""

    def __init__(self) -> None:
        self.users = {
            "alice": User(
                login="alice",
                firstName="Alice",
                lastName="Doe",
                email="alice@example.org",
                status="active",
            ),
            "carol": User(login="carol", email="carol@example.org", status="inactive"),
        }
        self.hashes = {"alice": [b"{SSHA}old-alice"], "carol": [b"{SSHA}old-carol"]}
        self.writes: list[tuple[str, str]] = []

    def get_user(self, login: str) -> User:
        if login not in self.users:
            raise LdapException(f"User {login} not found")
        return self.users[login].model_copy()

    def get_user_by_email(self, email: str) -> User | None:
        for user in self.users.values():
            if user.email == email:
                return user.model_copy()
        return None

    def get_password_hashes(self, login: str) -> list[bytes]:
        if login not in self.hashes:
            raise LdapException(f"User {login} not found")
        return list(self.hashes[login])

    def replace_password(
        self, login: str, old_hashes: list[bytes], new_password: str
    ) -> None:
        if sorted(old_hashes) != sorted(self.hashes[login]):
            raise LdapException("no such value")
        self.hashes[login] = [f"{{SSHA}}{new_password}-{len(self.writes)}".encode()]
        self.writes.append((login, new_password))

    def reset_password(self, user: User, force: bool = False) -> User:
        found = self.get_user(user.login or "")
        found.password = "Generated1!abc"
        self.writes.append((found.login or "", "generated"))
        return found


@pytest.fixture(autouse=True)
def _clean() -> Iterator[None]:
    clear_reset_limits()
    yield
    clear_reset_limits()
    app.dependency_overrides.clear()


@pytest.fixture
def ldap() -> FakeLdap:
    return FakeLdap()


@pytest.fixture
def settings(tmp_path: Path) -> Settings:
    # The tokens revoked by a reset are under tmp_path
    return get_settings().model_copy(
        update={
            "ldap_user_web_password": SECRET,
            "web_api_url": "https://www.iot-lab.info",
            "experiments_home_path": str(tmp_path),
        }
    )


@pytest.fixture
def mails() -> Iterator[AsyncMock]:
    with patch(
        "app.services.users_service.send_template_email", new_callable=AsyncMock
    ) as send:
        yield send


@pytest.fixture
def client(ldap: FakeLdap, settings: Settings, mails: AsyncMock) -> TestClient:
    app.dependency_overrides[get_settings] = lambda: settings
    app.dependency_overrides[get_ldap_client] = lambda: ldap
    app.dependency_overrides[get_users_service] = lambda: UsersService(
        ldap,  # type: ignore[arg-type]
        settings,
    )
    return TestClient(app, raise_server_exceptions=False)


def _sent(mails: AsyncMock) -> list[tuple[str, str, dict, str]]:
    """(subject, template, context, recipient) of the mails sent"""
    return [(c.args[3], c.args[4], c.args[5], c.args[6]) for c in mails.call_args_list]


def _link(mails: AsyncMock) -> dict[str, str]:
    (_, template, context, _), *_ = _sent(mails)
    assert template == "reset-user-password-link.vm"
    url = urlsplit(context["link"])
    assert (url.scheme, url.netloc, url.path) == (
        "https",
        "www.iot-lab.info",
        "/testbed/reset-password",
    )
    # In the fragment, never sent to a server: no query string
    assert url.query == ""
    return {k: v[0] for k, v in parse_qs(url.fragment).items()}


def _confirm(client: TestClient, params: dict, password: str = NEW_PASSWORD):
    return client.post(
        "/users/reset_password/confirm",
        json={
            "login": params["login"],
            "expires": int(params["expires"]),
            "code": params["code"],
            "password": password,
        },
    )


class TestRequest:
    @pytest.mark.parametrize(
        "body",
        [
            {"email": "alice@example.org"},
            {"email": "nobody@example.org"},
            {"email": "carol@example.org"},
            {"login": "alice"},
            {"login": "nobody"},
            {"login": "bad,dn=x"},
        ],
    )
    def test_same_answer_for_any_account(self, client, body):
        r = client.post("/users/reset_password", json=body)
        assert r.status_code == 202
        assert r.json() == {
            "message": "If an active account matches, a password reset link "
            "was sent to its email address"
        }

    def test_changes_nothing(self, client, ldap, mails):
        client.post("/users/reset_password", json={"email": "alice@example.org"})
        assert ldap.writes == []
        assert ldap.hashes["alice"] == [b"{SSHA}old-alice"]

    def test_link_mailed_to_the_account(self, client, mails):
        before = int(time.time())
        client.post("/users/reset_password", json={"email": "alice@example.org"})
        [(subject, _, context, to)] = _sent(mails)
        assert to == "alice@example.org"
        assert context["user"].password is None
        params = _link(mails)
        assert params["login"] == "alice"
        expires = int(params["expires"])
        after = int(time.time())
        assert before + RESET_LINK_SECONDS <= expires <= after + RESET_LINK_SECONDS
        assert len(params["code"]) == 64

    def test_link_values_in_the_fragment(self, client, mails):
        client.post("/users/reset_password", json={"login": "alice"})
        [(_, _, context, _)] = _sent(mails)
        link = context["link"]
        assert link.startswith(
            "https://www.iot-lab.info/testbed/reset-password#login=alice&expires="
        )
        assert "?" not in link

    def test_no_link_without_password_hash(self, client, ldap, mails):
        ldap.hashes["alice"] = []
        r = client.post("/users/reset_password", json={"login": "alice"})
        assert r.status_code == 202
        mails.assert_not_called()

    def test_by_login(self, client, mails):
        client.post("/users/reset_password", json={"login": "alice"})
        assert _link(mails)["login"] == "alice"

    @pytest.mark.parametrize(
        "body", [{"email": "nobody@example.org"}, {"email": "carol@example.org"}]
    )
    def test_no_mail_for_unknown_or_inactive(self, client, mails, body):
        client.post("/users/reset_password", json=body)
        mails.assert_not_called()

    def test_mail_failure_same_answer(self, client, mails):
        mails.side_effect = OSError("smtp down")
        r = client.post("/users/reset_password", json={"email": "alice@example.org"})
        assert r.status_code == 202

    @pytest.mark.parametrize(
        "body", [{}, {"email": ""}, {"login": 3}, {"email": "a" * 250 + "@b.org"}]
    )
    def test_missing_identifier_400(self, client, body):
        r = client.post("/users/reset_password", json=body)
        assert r.status_code == 400

    def test_rendered_mail_has_link_no_password(self, ldap, settings):
        from app.utils.mail import _render

        user = ldap.get_user("alice")
        body = _render(
            "reset-user-password-link.vm",
            {
                "user": user,
                "apiurl": settings.web_api_url,
                "link": "https://x/testbed/reset-password?code=c",
                "minutes": 30,
            },
        )
        assert "https://x/testbed/reset-password?code=c" in body
        assert "30 minutes" in body
        assert "password :" not in body


class TestConfirm:
    def test_valid_code_sets_the_password(self, client, ldap, mails):
        client.post("/users/reset_password", json={"email": "alice@example.org"})
        r = _confirm(client, _link(mails))
        assert r.status_code == 200
        assert ldap.writes == [("alice", NEW_PASSWORD)]
        subject, template, context, to = _sent(mails)[-1]
        assert template == "reset-user-password-changed.vm"
        assert to == "alice@example.org"
        assert NEW_PASSWORD not in str(context)

    def test_code_reused_after_the_change_refused(self, client, ldap, mails):
        client.post("/users/reset_password", json={"email": "alice@example.org"})
        params = _link(mails)
        assert _confirm(client, params).status_code == 200
        r = _confirm(client, params, "Other1!pass")
        assert r.status_code == 400
        assert r.json()["message"] == "Invalid or expired reset link"
        assert ldap.writes == [("alice", NEW_PASSWORD)]

    def test_code_refused_after_a_password_change(self, client, ldap, mails):
        client.post("/users/reset_password", json={"login": "alice"})
        params = _link(mails)
        ldap.hashes["alice"] = [b"{SSHA}changed-meanwhile"]
        assert _confirm(client, params).status_code == 400
        assert ldap.writes == []

    def test_expired_refused(self, client, ldap):
        expires = int(time.time()) - 1
        code = reset_code(SECRET, "alice", expires, ldap.hashes["alice"])
        r = _confirm(client, {"login": "alice", "expires": str(expires), "code": code})
        assert r.status_code == 400
        assert r.json()["message"] == "Invalid or expired reset link"
        assert ldap.writes == []

    def test_expiry_too_far_refused(self, client, ldap):
        expires = int(time.time()) + RESET_LINK_SECONDS + 3600
        code = reset_code(SECRET, "alice", expires, ldap.hashes["alice"])
        r = _confirm(client, {"login": "alice", "expires": str(expires), "code": code})
        assert r.status_code == 400

    @pytest.mark.parametrize("field", ["code", "expires", "login"])
    def test_tampered_refused(self, client, ldap, mails, field):
        client.post("/users/reset_password", json={"email": "alice@example.org"})
        params = _link(mails)
        if field == "code":
            params["code"] = ("0" if params["code"][0] != "0" else "1") + params[
                "code"
            ][1:]
        elif field == "expires":
            params["expires"] = str(int(params["expires"]) - 60)
        else:
            ldap.hashes["mallory"] = list(ldap.hashes["alice"])
            ldap.users["mallory"] = User(
                login="mallory", email="m@example.org", status="active"
            )
            params["login"] = "mallory"
        r = _confirm(client, params)
        assert r.status_code == 400
        assert r.json()["message"] == "Invalid or expired reset link"
        assert ldap.writes == []

    def test_code_of_another_ldap_password_refused(self, client, ldap):
        expires = int(time.time()) + 600
        code = reset_code("other", "alice", expires, ldap.hashes["alice"])
        r = _confirm(client, {"login": "alice", "expires": str(expires), "code": code})
        assert r.status_code == 400

    def test_ldap_password_change_invalidates_a_pending_code(
        self, client, ldap, mails, settings
    ):
        client.post("/users/reset_password", json={"email": "alice@example.org"})
        params = _link(mails)
        settings.ldap_user_web_password = "rotated-service-password"
        r = _confirm(client, params)
        assert r.status_code == 400
        assert ldap.writes == []

    def test_key_derived_from_the_ldap_password(self):
        import hashlib
        import hmac

        from app.services.users_service import reset_key

        expected = hmac.new(
            SECRET.encode(), b"iotlab-password-reset", hashlib.sha256
        ).digest()
        assert reset_key(SECRET) == expected
        assert reset_key("other") != expected

    @pytest.mark.parametrize("login", ["nobody", "carol", "bad,dn=x"])
    def test_unknown_inactive_or_invalid_login_refused(self, client, ldap, login):
        expires = int(time.time()) + 600
        code = reset_code(SECRET, login, expires, ldap.hashes.get(login, []))
        r = _confirm(client, {"login": login, "expires": str(expires), "code": code})
        assert r.status_code == 400
        assert r.json()["message"] == "Invalid or expired reset link"
        assert ldap.writes == []

    @pytest.mark.parametrize("password", ["short", "alllowercase1!", ""])
    def test_password_rules(self, client, ldap, mails, password):
        client.post("/users/reset_password", json={"email": "alice@example.org"})
        params = _link(mails)
        r = _confirm(client, params, password)
        assert r.status_code == 400
        assert ldap.writes == []
        # The code stays valid: nothing changed
        assert _confirm(client, params).status_code == 200

    def test_change_notice_failure_still_200(self, client, ldap, mails):
        client.post("/users/reset_password", json={"email": "alice@example.org"})
        params = _link(mails)
        mails.side_effect = OSError("smtp down")
        assert _confirm(client, params).status_code == 200
        assert ldap.writes == [("alice", NEW_PASSWORD)]

    @pytest.mark.parametrize("expires", ["1767225600", -1, 1767225600.5])
    def test_expires_strict_int(self, client, expires):
        r = client.post(
            "/users/reset_password/confirm",
            json={"login": "alice", "expires": expires, "code": "c", "password": "p"},
        )
        assert r.status_code == 422

    def test_no_password_hash_refused(self, client, ldap):
        ldap.hashes["alice"] = []
        expires = int(time.time()) + 600
        code = reset_code(SECRET, "alice", expires, [])
        r = _confirm(client, {"login": "alice", "expires": str(expires), "code": code})
        assert r.status_code == 400
        assert ldap.writes == []

    def test_missing_fields_422(self, client):
        r = client.post("/users/reset_password/confirm", json={"login": "alice"})
        assert r.status_code == 422

    def test_ldap_error_500(self, client, ldap):
        ldap.get_password_hashes = MagicMock(side_effect=RuntimeError("down"))
        expires = int(time.time()) + 600
        r = _confirm(client, {"login": "alice", "expires": str(expires), "code": "x"})
        assert r.status_code == 500


class TestRateLimits:
    def test_request_three_mails_per_account(self, client, mails):
        body = {"email": "alice@example.org"}
        for _ in range(3):
            r = client.post("/users/reset_password", json=body)
            assert r.status_code == 202
        # Over the budget of the account: the same answer, no mail
        r = client.post("/users/reset_password", json={"email": "ALICE@example.org"})
        assert r.status_code == 202
        assert r.json() == RESET_REQUESTED
        assert mails.call_count == 3

    def test_email_and_login_share_the_budget(self, client, mails):
        for _ in range(3):
            client.post("/users/reset_password", json={"login": "alice"})
        r = client.post("/users/reset_password", json={"email": "alice@example.org"})
        assert r.status_code == 202
        assert mails.call_count == 3

    def test_requests_by_email_count_the_login(self, client, mails):
        for _ in range(3):
            client.post("/users/reset_password", json={"email": "alice@example.org"})
        r = client.post("/users/reset_password", json={"login": "alice"})
        assert r.status_code == 202
        assert mails.call_count == 3

    def test_over_budget_known_login_same_as_unknown_login(self, client, mails):
        """No email-to-login oracle: after the requests by email of an
        account, its login answers as a login that does not exist"""
        for _ in range(3):
            client.post("/users/reset_password", json={"email": "alice@example.org"})
        known = client.post("/users/reset_password", json={"login": "alice"})
        unknown = client.post("/users/reset_password", json={"login": "nobody"})
        assert known.status_code == unknown.status_code == 202
        assert known.json() == unknown.json()
        assert dict(known.headers) == dict(unknown.headers)
        assert "retry-after" not in known.headers
        assert "retry-after" not in unknown.headers
        assert mails.call_count == 3

    def test_request_twenty_per_client(self, client):
        for index in range(20):
            r = client.post(
                "/users/reset_password", json={"email": f"u{index}@example.org"}
            )
            assert r.status_code == 202
        r = client.post("/users/reset_password", json={"email": "u99@example.org"})
        assert r.status_code == 429
        assert 0 < int(r.headers["Retry-After"]) <= 3600

    def test_request_tables_hold_50000_keys(self):
        from app.core import rate_limit

        assert rate_limit.REQUEST_MAX_KEYS == 50000
        for table in (
            rate_limit.RESET_REQUEST_BY_CLIENT,
            rate_limit.RESET_REQUEST_BY_ACCOUNT,
        ):
            assert table._max_keys == 50000
            assert table._evict is False

    def test_full_client_table_202_no_mail(self, client, mails, monkeypatch, caplog):
        import app.routers.users as users_router

        table = RateLimit(limit=20, window=3600, max_keys=1)
        table.acquire("other-client")
        monkeypatch.setattr(users_router, "RESET_REQUEST_BY_CLIENT", table)
        with caplog.at_level("WARNING", logger="app.core.rate_limit"):
            for _ in range(2):
                r = client.post(
                    "/users/reset_password", json={"email": "alice@example.org"}
                )
                assert r.status_code == 202
                assert r.json() == RESET_REQUESTED
        mails.assert_not_called()
        # Logged once per minute at most
        assert [rec.message for rec in caplog.records].count(
            "Password reset requests: client table full, no mail"
        ) == 1

    def test_full_account_table_202_no_mail(self, client, mails, monkeypatch, caplog):
        import app.services.users_service as users_service

        table = RateLimit(limit=3, window=3600, max_keys=1)
        table.acquire("someone@example.org")
        monkeypatch.setattr(users_service, "RESET_REQUEST_BY_ACCOUNT", table)
        body = {"email": "alice@example.org"}
        with caplog.at_level("WARNING", logger="app.core.rate_limit"):
            r = client.post("/users/reset_password", json=body)
        assert r.status_code == 202
        mails.assert_not_called()
        assert "account table full" in caplog.text

    def test_confirm_ten_per_login(self, client, ldap, mails):
        client.post("/users/reset_password", json={"email": "alice@example.org"})
        params = _link(mails)
        bad = dict(params, code="0" * 64)
        for _ in range(10):
            assert _confirm(client, bad).status_code == 400
        r = _confirm(client, params)
        assert r.status_code == 429
        assert 0 < int(r.headers["Retry-After"]) <= 900
        assert ldap.writes == []

    def test_confirm_thirty_per_client_checked_first(self, client, ldap, mails):
        client.post("/users/reset_password", json={"email": "alice@example.org"})
        params = _link(mails)
        for index in range(30):
            r = _confirm(client, dict(params, login=f"user{index}"))
            assert r.status_code == 400
        r = _confirm(client, params)
        assert r.status_code == 429
        assert 0 < int(r.headers["Retry-After"]) <= 900
        assert ldap.writes == []

    def test_flood_of_logins_never_blocks_a_confirm(
        self, client, ldap, mails, monkeypatch
    ):
        """The per-login table evicts its least recently hit keys: random
        logins can't fill it (the per-client limit is another address)"""
        import app.routers.users as users_router

        monkeypatch.setattr(
            users_router,
            "RESET_CONFIRM_BY_LOGIN",
            RateLimit(limit=10, window=900, max_keys=3, evict=True),
        )
        monkeypatch.setattr(
            users_router,
            "RESET_CONFIRM_BY_CLIENT",
            RateLimit(limit=1000, window=900, evict=True),
        )
        client.post("/users/reset_password", json={"email": "alice@example.org"})
        params = _link(mails)
        for index in range(20):
            _confirm(client, dict(params, login=f"flood{index}"))
        assert _confirm(client, params).status_code == 200
        assert ldap.writes == [("alice", NEW_PASSWORD)]

    def test_confirm_tables_evict(self):
        from app.core import rate_limit

        assert rate_limit.RESET_CONFIRM_BY_LOGIN._evict is True
        assert rate_limit.RESET_CONFIRM_BY_CLIENT._evict is True


class TestNoLdapPassword:
    """Safety net: no LDAP service password, no key for the codes"""

    @pytest.fixture
    def settings(self) -> Settings:
        return get_settings().model_copy(update={"ldap_user_web_password": ""})

    def test_request_503(self, client, mails):
        r = client.post("/users/reset_password", json={"email": "alice@example.org"})
        assert r.status_code == 503
        assert r.json()["message"] == "Password reset disabled"
        mails.assert_not_called()

    def test_confirm_503(self, client, ldap):
        r = _confirm(client, {"login": "alice", "expires": "1", "code": "x"})
        assert r.status_code == 503
        assert ldap.writes == []


class TestAdminReset:
    def test_anonymous_401(self, client, ldap):
        r = client.post("/users/alice/reset_password")
        assert r.status_code == 401
        assert ldap.writes == []

    def test_user_403(self, client, ldap):
        app.dependency_overrides[get_current_user] = lambda: _USER
        app.dependency_overrides[get_admin_user] = lambda: (_ for _ in ()).throw(
            HTTPException(403, "Admin role required")
        )
        r = client.post("/users/alice/reset_password")
        assert r.status_code == 403
        assert ldap.writes == []

    def test_admin_resets_and_mails(self, client, ldap, mails):
        app.dependency_overrides[get_admin_user] = lambda: _ADMIN
        r = client.post("/users/alice/reset_password")
        assert r.status_code == 200
        assert ldap.writes == [("alice", "generated")]
        [(_, template, context, to)] = _sent(mails)
        assert template == "reset-user-password.vm"
        assert to == "alice@example.org"
        assert context["user"].password == "Generated1!abc"

    def test_admin_reset_works_without_secret(self, client, ldap, settings):
        settings.ldap_user_web_password = ""
        app.dependency_overrides[get_admin_user] = lambda: _ADMIN
        assert client.post("/users/alice/reset_password").status_code == 200

    def test_admin_unknown_404(self, client):
        app.dependency_overrides[get_admin_user] = lambda: _ADMIN
        assert client.post("/users/nobody/reset_password").status_code == 404

    def test_admin_invalid_login_400(self, client):
        app.dependency_overrides[get_admin_user] = lambda: _ADMIN
        assert client.post("/users/bad%2Cdn=x/reset_password").status_code == 400
