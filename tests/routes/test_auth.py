# SPDX-FileCopyrightText: 2026 Inria
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Tests for the endpoints of the personal tokens and of the portal session."""

import base64
import logging
import threading
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec
from fastapi.testclient import TestClient

from app.clients.ldap_client import LdapException
from app.core.auth_cache import get_auth_cache
from app.core.config import Settings, get_settings
from app.core.deps import (
    get_experiments_service,
    get_ldap_client,
    get_tokens_service,
    get_users_service,
)
from app.core.rate_limit import get_login_limiter
from app.core.scopes import DEFAULT_SCOPES
from app.core.session import (
    SESSION_COOKIE,
    SESSION_MAX_AGE_SECONDS,
    SessionState,
    renew_session,
)
from app.core.tokens import verify
from app.main import app
from app.schemas.user import User
from app.services import tokens_service as tokens_module
from app.services.tokens_service import TokensService
from app.services.users_service import UsersService

DAY = 86400
YEAR = 365 * DAY


def _pem() -> str:
    key = ec.generate_private_key(ec.SECP256R1())
    return key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    ).decode()


@pytest.fixture(autouse=True)
def _reset_limiter() -> Iterator[None]:
    get_login_limiter().clear()
    yield
    get_login_limiter().clear()


@pytest.fixture
def settings(tmp_path: Path) -> Settings:
    return get_settings().model_copy(
        update={"jwt_private_key": _pem(), "experiments_home_path": str(tmp_path)}
    )


@pytest.fixture
def tokens(settings: Settings) -> TokensService:
    return TokensService(settings)


@pytest.fixture
def ldap() -> MagicMock:
    ldap = MagicMock()
    ldap.resolve_login.side_effect = lambda login: login
    ldap.get_user.return_value = User(login="alice", status="active")
    ldap.get_uid_number.return_value = 20001
    ldap.is_user_admin.return_value = False
    return ldap


@pytest.fixture
def users_service(
    ldap: MagicMock, settings: Settings, tokens: TokensService
) -> UsersService:
    return UsersService(ldap, settings, tokens)


@pytest.fixture
def client(
    settings: Settings,
    tokens: TokensService,
    ldap: MagicMock,
    users_service: UsersService,
) -> Iterator[TestClient]:
    experiments = MagicMock()
    experiments.get_nodes = AsyncMock(return_value=[])
    app.dependency_overrides.update(
        {
            get_settings: lambda: settings,
            get_tokens_service: lambda: tokens,
            get_ldap_client: lambda: ldap,
            get_users_service: lambda: users_service,
            get_experiments_service: lambda: experiments,
        }
    )
    yield TestClient(app, raise_server_exceptions=False)
    app.dependency_overrides.clear()


def _basic(login: str, password: str) -> dict[str, str]:
    raw = base64.b64encode(f"{login}:{password}".encode()).decode()
    return {"Authorization": f"Basic {raw}"}


def _bearer(value: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {value}"}


def _ask_token(client: TestClient, **body: object):
    payload: dict[str, object] = {"login": "alice", "password": "secret", "name": "ci"}
    payload.update(body)
    return client.post("/auth/token", json=payload)


def _use(client: TestClient, value: str) -> None:
    """Send this session cookie on every path (the cookie of the API has
    the path /api, the test client calls the routes without it)"""
    client.cookies.clear()
    client.cookies.set(SESSION_COOKIE, value)


def _access_lines(caplog: pytest.LogCaptureFixture) -> list[str]:
    return [r.getMessage() for r in caplog.records if r.name == "app.access"]


def _login(client: TestClient):
    return client.post("/auth/session", json={"login": "alice", "password": "secret"})


def _login_as(client: TestClient, login: str):
    return client.post("/auth/session", json={"login": login, "password": "secret"})


def _session(
    tokens: TokensService,
    monkeypatch: pytest.MonkeyPatch,
    age: int,
    auth_age: int,
) -> tuple[str, dict]:
    """A session issued `age` seconds ago, authenticated `auth_age` ago"""
    now = datetime.now(UTC)
    monkeypatch.setattr(tokens_module, "_now", lambda: now - timedelta(seconds=age))
    try:
        return tokens.create(
            "alice",
            20001,
            "portal",
            frozenset(),
            now + timedelta(days=10),
            "session",
            auth_time=int(now.timestamp()) - auth_age,
        )
    finally:
        monkeypatch.undo()


# --- /auth/token -------------------------------------------------------------


def test_token_from_password(client, settings, tokens, ldap):
    r = _ask_token(client)
    assert r.status_code == 200
    body = r.json()
    claims = verify(body["token"], settings)
    assert claims.sub == "alice"
    assert claims.uid == 20001
    assert claims.kind == "personal"
    assert claims.jti == body["jti"]
    assert body["name"] == "ci"
    assert [t["jti"] for t in tokens.list("alice")] == [body["jti"]]
    ldap.bind_user.assert_called_once_with("alice", "secret")
    # the token authenticates
    assert client.get("/nodes", headers=_bearer(body["token"])).status_code == 200


def test_token_from_basic_password(client, settings, ldap):
    r = client.post("/auth/token", json={"name": "ci"}, headers=_basic("alice", "pw"))
    assert r.status_code == 200
    assert verify(r.json()["token"], settings).sub == "alice"
    ldap.bind_user.assert_called_once_with("alice", "pw")


def test_token_wrong_password_401(client, ldap, tokens):
    ldap.bind_user.side_effect = LdapException("Authentication failed")
    assert _ask_token(client).status_code == 401
    assert tokens.list("alice") == []


def test_token_without_credentials_401(client):
    assert client.post("/auth/token", json={"name": "ci"}).status_code == 401


def test_token_default_scopes(client, settings):
    body = _ask_token(client).json()
    assert set(body["scopes"]) == DEFAULT_SCOPES
    assert verify(body["token"], settings).scopes == DEFAULT_SCOPES


def test_token_asked_scopes(client, settings):
    body = _ask_token(client, scopes=["read", "destinations"]).json()
    assert body["scopes"] == ["destinations", "read"]
    assert verify(body["token"], settings).scopes == {"read", "destinations"}


@pytest.mark.parametrize("scopes", [["account"], ["tokens"], ["unknown"], []])
def test_token_scope_account_refused(client, tokens, scopes):
    assert _ask_token(client, scopes=scopes).status_code == 422
    assert tokens.list("alice") == []


def test_token_admin_scope_non_admin_403(client, ldap):
    assert _ask_token(client, scopes=["admin"]).status_code == 403
    ldap.is_user_admin.return_value = True
    get_auth_cache().clear()  # the admin check is cached
    r = _ask_token(client, scopes=["admin", "read"])
    assert r.status_code == 200
    assert r.json()["scopes"] == ["admin", "read"]


def test_token_never(client, settings, tokens):
    body = _ask_token(client, expires="never").json()
    assert body["expires"] is None
    assert verify(body["token"], settings).exp is None
    assert tokens.list("alice")[0]["expires"] is None


@pytest.mark.parametrize(
    ("expires", "days"), [(None, 365), ("7d", 7), ("30d", 30), ("90d", 90), ("1y", 365)]
)
def test_token_expiry_durations(client, settings, expires, days):
    body = _ask_token(client, **({"expires": expires} if expires else {})).json()
    exp = verify(body["token"], settings).exp
    expected = datetime.now(UTC).timestamp() + days * DAY
    assert exp is not None and abs(exp - expected) < 60
    assert datetime.fromisoformat(body["expires"]).timestamp() == exp


def test_token_expiry_date(client, settings):
    day = date.today() + timedelta(days=3)
    body = _ask_token(client, expires=day.isoformat()).json()
    exp = verify(body["token"], settings).exp
    end = datetime(day.year, day.month, day.day, 23, 59, 59, tzinfo=UTC)
    assert exp == int(end.timestamp())


@pytest.mark.parametrize("expires", ["2020-01-01", "3d", "tomorrow", "1y2"])
def test_token_bad_expiry_422(client, tokens, expires):
    assert _ask_token(client, expires=expires).status_code == 422
    assert tokens.list("alice") == []


def test_token_rate_limited(client, ldap):
    ldap.bind_user.side_effect = LdapException("Authentication failed")
    for _ in range(10):
        assert _ask_token(client).status_code == 401
    r = _ask_token(client)
    assert r.status_code == 429
    assert 0 < int(r.headers["Retry-After"]) <= 60
    assert ldap.bind_user.call_count == 10
    # the session login shares the limit of the login, so does its email
    assert _login(client).status_code == 429
    ldap.resolve_login.side_effect = lambda login: login.split("@")[0]
    assert _ask_token(client, login="alice@example.org").status_code == 429
    # another login is not limited
    r = client.post(
        "/auth/token", json={"login": "bobby", "password": "x", "name": "ci"}
    )
    assert r.status_code == 401


def test_rate_limit_per_login_across_addresses(client, ldap):
    ldap.bind_user.side_effect = LdapException("Authentication failed")
    for i in range(11):
        other = TestClient(app, client=(f"192.0.2.{i}", 40000))
        r = _ask_token(other)
    assert r.status_code == 429
    assert int(r.headers["Retry-After"]) > 0
    assert ldap.bind_user.call_count == 10


def test_rate_limit_per_address_across_logins(client, ldap):
    ldap.bind_user.side_effect = LdapException("Authentication failed")
    for i in range(60):
        assert _ask_token(client, login=f"user{i}").status_code == 401
    r = _ask_token(client, login="user60")
    assert r.status_code == 429
    assert int(r.headers["Retry-After"]) > 0
    # another address is not limited
    other = TestClient(app, client=("192.0.2.1", 40000))
    assert _ask_token(other, login="user61").status_code == 401


def test_old_password_cannot_mint_after_change(client, tokens, ldap):
    """The auth cache never serves an issuance: after a password change the
    old password is refused at once"""
    _ask_token(client)  # fills the auth cache with the old password
    r = client.put(
        "/user/password",
        json={
            "old_password": "secret",
            "new_password": "NewPassw0rd!",
            "confirm_new_password": "NewPassw0rd!",
        },
        headers=_basic("alice", "secret"),
    )
    assert r.status_code == 200
    assert tokens.list("alice") == []

    def bind(login: str, password: str) -> None:
        if password == "secret":
            raise LdapException("Authentication failed")

    ldap.bind_user.side_effect = bind
    assert _ask_token(client).status_code == 401
    assert _login(client).status_code == 401
    r = client.post(
        "/user/tokens", json={"name": "x"}, headers=_basic("alice", "secret")
    )
    assert r.status_code == 401
    assert tokens.list("alice") == []
    # the new password works
    assert _ask_token(client, password="NewPassw0rd!").status_code == 200


def test_cors_never_allows_credentials(client):
    _use(client, _login(client).cookies[SESSION_COOKIE])
    r = client.get("/nodes", headers={"Origin": "https://evil.example"})
    assert r.headers.get("access-control-allow-credentials") != "true"
    assert r.headers.get("access-control-allow-origin") == "*"
    r = client.options(
        "/nodes",
        headers={
            "Origin": "https://evil.example",
            "Access-Control-Request-Method": "GET",
        },
    )
    assert r.headers.get("access-control-allow-credentials") != "true"


@pytest.mark.parametrize("login", ["alice ", " alice", "alice  ", "ALICE", "al ice"])
def test_login_form_refused_without_bind(client, ldap, login):
    r = _ask_token(client, login=login)
    assert r.status_code == 401
    assert _login_as(client, login).status_code == 401
    r = client.get("/nodes", headers=_basic(login, "secret"))
    assert r.status_code == 401
    ldap.bind_user.assert_not_called()


def test_legacy_login_reaches_bind(client, ldap):
    """A uid created before the account rule (LOGIN_PATTERN) still binds"""
    ldap.get_user.return_value = User(login="old_user.1", status="active")
    r = client.get("/nodes", headers=_basic("old_user.1", "secret"))
    assert r.status_code == 200
    ldap.bind_user.assert_called_once_with("old_user.1", "secret")
    assert _ask_token(client, login="old_user.1").status_code == 200


def test_login_variants_never_bind(client, ldap):
    """Whitespace variants of a login have their own counter: they must
    never reach LDAP, where they would bind as the login"""
    ldap.bind_user.side_effect = LdapException("Authentication failed")
    for i in range(11):
        assert _ask_token(client, login="alice" + " " * i).status_code in (401, 429)
    for i in range(1, 11):
        assert _ask_token(client, login=" " * i + "alice").status_code == 401
    assert ldap.bind_user.call_count == 1


def test_tokens_disabled_503(client, settings, ldap):
    settings.jwt_private_key = ""
    r = _ask_token(client)
    assert r.status_code == 503
    assert r.json()["detail"] == "tokens disabled"
    assert _login(client).status_code == 503
    r = client.post("/user/tokens", json={"name": "ci"}, headers=_basic("alice", "pw"))
    assert r.status_code == 503
    ldap.bind_user.assert_called_once_with("alice", "pw")
    # Basic keeps working
    assert client.get("/nodes", headers=_basic("alice", "pw")).status_code == 200
    assert client.get("/auth/jwks.json").json() == {"keys": []}


def test_token_self_revoke(client, tokens):
    body = _ask_token(client).json()
    r = client.delete("/auth/token", headers=_bearer(body["token"]))
    assert r.status_code == 204
    assert tokens.list("alice") == []
    assert client.get("/nodes", headers=_bearer(body["token"])).status_code == 401
    r = client.delete("/auth/token", headers=_bearer(body["token"]))
    assert r.status_code == 401


def test_token_self_revoke_needs_bearer(client):
    assert client.delete("/auth/token").status_code == 401
    r = client.delete("/auth/token", headers=_basic("alice", "pw"))
    assert r.status_code == 401


def test_jwks(client, settings):
    keys = client.get("/auth/jwks.json").json()["keys"]
    assert len(keys) == 1
    assert keys[0]["kty"] == "EC"
    assert keys[0]["kid"] == settings.jwt_key_id
    assert keys[0]["alg"] == "ES256"


# --- /auth/session -----------------------------------------------------------


def test_session_cookie_flags(client, settings, tokens):
    r = _login(client)
    assert r.status_code == 200
    assert r.json()["login"] == "alice"
    cookie = r.headers["set-cookie"]
    attributes = [a.strip().lower() for a in cookie.split(";")]
    assert attributes[0].startswith(f"{SESSION_COOKIE}=")
    assert "httponly" in attributes
    assert "samesite=strict" in attributes
    assert "secure" in attributes
    assert "path=/api" in attributes
    assert f"max-age={SESSION_MAX_AGE_SECONDS}" in attributes
    claims = verify(r.cookies[SESSION_COOKIE], settings)
    assert claims.kind == "session"
    assert abs(claims.auth_time - datetime.now(UTC).timestamp()) < 60
    assert [t["kind"] for t in tokens.list("alice")] == ["session"]


def test_session_cookie_not_secure_when_disabled(client, settings):
    settings.session_cookie_secure = False
    cookie = _login(client).headers["set-cookie"].lower()
    assert "secure" not in [a.strip() for a in cookie.split(";")]


def test_session_wrong_password_401(client, ldap):
    ldap.bind_user.side_effect = LdapException("Authentication failed")
    r = _login(client)
    assert r.status_code == 401
    assert "set-cookie" not in r.headers


def test_session_logout_revokes(client, tokens):
    value = _login(client).cookies[SESSION_COOKIE]
    _use(client, value)
    assert client.get("/nodes").status_code == 200
    r = client.delete("/auth/session")
    assert r.status_code == 204
    assert f'{SESSION_COOKIE}=""' in r.headers["set-cookie"]
    assert "max-age=0" in r.headers["set-cookie"].lower()
    assert tokens.list("alice") == []
    _use(client, value)
    assert client.get("/nodes").status_code == 401


def test_session_logout_without_cookie(client):
    assert client.delete("/auth/session").status_code == 204


def test_session_fresh_not_renewed(client):
    _use(client, _login(client).cookies[SESSION_COOKIE])
    r = client.get("/nodes")
    assert r.status_code == 200
    assert "set-cookie" not in r.headers


def test_session_sliding_and_one_year_cap(client, settings, tokens, monkeypatch):
    # issued 2 days ago: renewed, auth_time kept, the old one revoked
    old, record = _session(tokens, monkeypatch, age=2 * DAY, auth_age=10 * DAY)
    _use(client, old)
    r = client.get("/nodes")
    assert r.status_code == 200
    new = r.cookies[SESSION_COOKIE]
    assert f"max-age={SESSION_MAX_AGE_SECONDS}" in r.headers["set-cookie"].lower()
    claims = verify(new, settings)
    old_claims = verify(old, settings)
    assert claims.kind == "session"
    assert claims.auth_time == old_claims.auth_time
    assert claims.jti != record["jti"]
    # the old cookie: valid 60 s more (parallel requests), no new session
    jtis = {t["jti"]: t["expires"] for t in tokens.list("alice")}
    assert set(jtis) == {record["jti"], claims.jti}
    left = datetime.fromisoformat(jtis[record["jti"]]) - datetime.now(UTC)
    assert 50 < left.total_seconds() <= 60
    r = client.get("/nodes")
    assert r.status_code == 200
    assert "set-cookie" not in r.headers
    assert len(tokens.list("alice")) == 2
    later = datetime.now(UTC) + timedelta(seconds=61)
    monkeypatch.setattr(tokens_module, "_now", lambda: later)
    assert client.get("/nodes").status_code == 401
    _use(client, new)
    assert client.get("/nodes").status_code == 200
    monkeypatch.undo()

    # near one year: renewed up to auth_time + 1 year only
    tokens.revoke_all("alice")
    old, _ = _session(tokens, monkeypatch, age=2 * DAY, auth_age=YEAR - 3600)
    _use(client, old)
    r = client.get("/nodes")
    claims = verify(r.cookies[SESSION_COOKIE], settings)
    assert claims.exp == claims.auth_time + YEAR
    max_age = int(r.headers["set-cookie"].lower().split("max-age=")[1].split(";")[0])
    assert 3500 < max_age <= 3600

    # one year reached: no renewal, the session ends at its exp
    tokens.revoke_all("alice")
    old, record = _session(tokens, monkeypatch, age=2 * DAY, auth_age=YEAR + 10)
    _use(client, old)
    r = client.get("/nodes")
    assert r.status_code == 200
    assert "set-cookie" not in r.headers
    assert [t["jti"] for t in tokens.list("alice")] == [record["jti"]]


def test_concurrent_renewals_open_one_session(tokens, settings, monkeypatch):
    old, _ = _session(tokens, monkeypatch, age=2 * DAY, auth_age=3 * DAY)
    state = SessionState(claims=verify(old, settings), tokens=tokens, settings=settings)
    barrier = threading.Barrier(4)

    def renew(_: int) -> tuple[str, int] | None:
        barrier.wait()
        return renew_session(state)

    with ThreadPoolExecutor(4) as pool:
        results = list(pool.map(renew, range(4)))
    assert len([r for r in results if r is not None]) == 1
    assert len(tokens.list("alice")) == 2


def test_session_renewed_on_error_response(client, tokens, monkeypatch):
    """A refused request of a valid session still gets the new cookie: the
    old one is revoked"""
    old, _ = _session(tokens, monkeypatch, age=2 * DAY, auth_age=DAY * 3)
    _use(client, old)
    r = client.get("/users")
    assert r.status_code == 403
    assert SESSION_COOKIE in r.cookies


def test_session_cookie_refuses_foreign_origin(client, tokens, ldap):
    _use(client, _login(client).cookies[SESSION_COOKIE])
    body = {"city": "Grenoble"}
    r = client.put("/user", json=body, headers={"Origin": "https://evil.example"})
    assert r.status_code == 403
    r = client.put("/user", json=body, headers={"Origin": "null"})
    assert r.status_code == 403
    ldap.modify_user.assert_not_called()
    r = client.post(
        "/user/tokens", json={"name": "x"}, headers={"Origin": "https://evil.example"}
    )
    assert r.status_code == 403
    # a read is not refused
    r = client.get("/nodes", headers={"Origin": "https://evil.example"})
    assert r.status_code == 200
    # the own origin and no origin are accepted
    r = client.put("/user", json=body, headers={"Origin": "http://testserver"})
    assert r.status_code == 200
    assert client.put("/user", json=body).status_code == 200
    # the own origin behind a proxy: the scheme of X-Forwarded-Proto
    https = TestClient(app, base_url="https://testserver")
    _use(https, client.cookies[SESSION_COOKIE])
    r = https.put("/user", json=body, headers={"Origin": "http://testserver"})
    assert r.status_code == 403
    r = https.put("/user", json=body, headers={"Origin": "https://testserver"})
    assert r.status_code == 200


def test_session_origin_behind_uvicorn_proxy_headers(client, tokens):
    """Behind Apache: uvicorn's ProxyHeadersMiddleware of a trusted client
    gives the scheme of X-Forwarded-Proto, the Host header is kept"""
    from uvicorn.middleware.proxy_headers import ProxyHeadersMiddleware

    value = _login(client).cookies[SESSION_COOKIE]
    proxied = TestClient(
        ProxyHeadersMiddleware(app, trusted_hosts="testclient"),
        base_url="http://iot-lab.example",
    )
    _use(proxied, value)
    body = {"city": "Grenoble"}
    forwarded = {"X-Forwarded-Proto": "https", "X-Forwarded-For": "192.0.2.1"}
    r = proxied.put(
        "/user", json=body, headers={**forwarded, "Origin": "https://iot-lab.example"}
    )
    assert r.status_code == 200
    r = proxied.put(
        "/user", json=body, headers={**forwarded, "Origin": "https://evil.example"}
    )
    assert r.status_code == 403
    r = proxied.put(
        "/user", json=body, headers={**forwarded, "Origin": "http://iot-lab.example"}
    )
    assert r.status_code == 403


def test_logins_logged_with_scheme_password(client, caplog):
    with caplog.at_level(logging.INFO, logger="app.access"):
        assert _ask_token(client).status_code == 200
        token_line = _access_lines(caplog)[-1]
        assert _login(client).status_code == 200
        session_line = _access_lines(caplog)[-1]
    assert '"POST /auth/token" 200' in token_line
    assert ' alice password "testclient"' in token_line
    assert '"POST /auth/session" 200' in session_line
    assert ' alice password "testclient"' in session_line
    assert "secret" not in caplog.text


def test_token_name_logged_quoted(client, caplog):
    with caplog.at_level(logging.INFO, logger="app.routers.auth"):
        assert _ask_token(client, name="ci\nforged line").status_code == 200
    assert "('ci\\nforged line')" in caplog.text


def test_foreign_origin_with_basic_not_refused(client):
    r = client.put(
        "/user",
        json={"city": "Grenoble"},
        headers={**_basic("alice", "pw"), "Origin": "https://evil.example"},
    )
    assert r.status_code == 200


def test_session_logout_refuses_foreign_origin(client, tokens):
    _use(client, _login(client).cookies[SESSION_COOKIE])
    r = client.delete("/auth/session", headers={"Origin": "https://evil.example"})
    assert r.status_code == 403
    assert len(tokens.list("alice")) == 1


# --- /user/tokens ------------------------------------------------------------


def test_user_tokens_with_session(client, settings, tokens):
    _use(client, _login(client).cookies[SESSION_COOKIE])
    r = client.post("/user/tokens", json={"name": "laptop", "expires": "30d"})
    assert r.status_code == 200
    created = r.json()
    assert verify(created["token"], settings).name == "laptop"
    listed = client.get("/user/tokens").json()
    assert {t["kind"] for t in listed} == {"session", "personal"}
    assert all("token" not in t for t in listed)
    r = client.delete(f"/user/tokens/{created['jti']}")
    assert r.status_code == 204
    assert [t["kind"] for t in tokens.list("alice")] == ["session"]
    assert client.delete(f"/user/tokens/{created['jti']}").status_code == 404


def test_user_tokens_with_basic_password(client):
    headers = _basic("alice", "pw")
    r = client.post("/user/tokens", json={"name": "ci"}, headers=headers)
    assert r.status_code == 200
    assert len(client.get("/user/tokens", headers=headers).json()) == 1


def test_user_tokens_scopes_checked(client, ldap):
    headers = _basic("alice", "pw")
    r = client.post(
        "/user/tokens", json={"name": "ci", "scopes": ["account"]}, headers=headers
    )
    assert r.status_code == 422
    r = client.post(
        "/user/tokens", json={"name": "ci", "scopes": ["admin"]}, headers=headers
    )
    assert r.status_code == 403


def test_tokens_routes_refuse_bearer(client, tokens):
    value = _ask_token(client).json()["token"]
    jti = tokens.list("alice")[0]["jti"]
    headers = _bearer(value)
    assert client.get("/user/tokens", headers=headers).status_code == 403
    r = client.post("/user/tokens", json={"name": "x"}, headers=headers)
    assert r.status_code == 403
    assert client.delete(f"/user/tokens/{jti}", headers=headers).status_code == 403
    assert client.get("/user/tokens", headers=_basic("alice", value)).status_code == 403
    assert len(tokens.list("alice")) == 1


# --- revocation of every token -----------------------------------------------


def _two_tokens(client: TestClient, tokens: TokensService) -> None:
    _ask_token(client)
    _login(client)
    assert len(tokens.list("alice")) == 2


def test_password_change_revokes_all(client, tokens, ldap):
    _two_tokens(client, tokens)
    r = client.put(
        "/user/password",
        json={
            "old_password": "secret",
            "new_password": "NewPassw0rd!",
            "confirm_new_password": "NewPassw0rd!",
        },
        headers=_basic("alice", "secret"),
    )
    assert r.status_code == 200
    ldap.modify_password.assert_called_once()
    assert tokens.list("alice") == []


def test_password_change_revocation_failure_500(client, tokens, ldap, monkeypatch):
    _two_tokens(client, tokens)

    def broken(login: str) -> int:
        raise OSError("read-only file system")

    monkeypatch.setattr(tokens, "revoke_all", broken)
    r = client.put(
        "/user/password",
        json={
            "old_password": "secret",
            "new_password": "NewPassw0rd!",
            "confirm_new_password": "NewPassw0rd!",
        },
        headers=_basic("alice", "secret"),
    )
    assert r.status_code == 500
    assert "tokens" in r.json()["detail"]
    ldap.modify_password.assert_called_once()


def _admin_reset(client: TestClient, ldap: MagicMock, monkeypatch, **kwargs):
    from app.services import users_service as users_module

    monkeypatch.setattr(users_module, "_send_tmpl", AsyncMock())
    ldap.is_user_admin.return_value = True
    ldap.reset_password.return_value = User(login="alice", email="a@b.fr")
    return client.post("/users/alice/reset_password", **kwargs)


def test_admin_password_reset_revokes_all(client, tokens, ldap, monkeypatch):
    _two_tokens(client, tokens)
    r = _admin_reset(client, ldap, monkeypatch, headers=_basic("admin", "pw"))
    assert r.status_code == 200
    ldap.reset_password.assert_called_once()
    assert tokens.list("alice") == []


def test_admin_password_reset_revocation_failure_500(client, tokens, ldap, monkeypatch):
    _two_tokens(client, tokens)

    def broken(login: str) -> int:
        raise OSError("read-only file system")

    monkeypatch.setattr(tokens, "revoke_all", broken)
    r = _admin_reset(client, ldap, monkeypatch, headers=_basic("admin", "pw"))
    assert r.status_code == 500
    assert "tokens" in r.json()["detail"]


RESET_SECRET = "ldap-service-password"


def _reset_confirm(
    client: TestClient,
    settings: Settings,
    ldap: MagicMock,
    monkeypatch: pytest.MonkeyPatch,
    **kwargs: object,
):
    """Confirm of a valid reset link of alice"""
    from app.services import users_service as users_module

    monkeypatch.setattr(users_module, "_send_tmpl", AsyncMock())
    monkeypatch.setattr(settings, "ldap_user_web_password", RESET_SECRET)
    ldap.get_user.return_value = User(login="alice", status="active", email="a@b.fr")
    hashes = [b"{SSHA}old-alice"]
    ldap.get_password_hashes.return_value = hashes
    expires = int(datetime.now(UTC).timestamp()) + 600
    code = users_module.reset_code(RESET_SECRET, "alice", expires, hashes)
    body = {
        "login": "alice",
        "expires": expires,
        "code": code,
        "password": "NewPassw0rd!",
    }
    return client.post("/users/reset_password/confirm", json=body, **kwargs)


def test_reset_confirm_revokes_all(client, tokens, settings, ldap, monkeypatch):
    _two_tokens(client, tokens)
    tokens.create("bob", 20002, "ci", DEFAULT_SCOPES, None, "personal")
    client.cookies.clear()
    r = _reset_confirm(client, settings, ldap, monkeypatch)
    assert r.status_code == 200
    ldap.replace_password.assert_called_once()
    assert tokens.list("alice") == []
    # only the tokens of the login reset
    assert len(tokens.list("bob")) == 1


def test_reset_confirm_revocation_failure_500(
    client, tokens, settings, ldap, monkeypatch
):
    _two_tokens(client, tokens)
    client.cookies.clear()

    def broken(login: str) -> int:
        raise OSError("read-only file system")

    monkeypatch.setattr(tokens, "revoke_all", broken)
    r = _reset_confirm(client, settings, ldap, monkeypatch)
    # the status of a password change whose revocation fails
    assert r.status_code == 500
    assert "tokens" in r.json()["detail"]
    ldap.replace_password.assert_called_once()


def test_reset_routes_take_no_cookie(
    client, tokens, settings, ldap, users_service, monkeypatch
):
    """The anonymous reset routes never authenticate by the session cookie:
    no Origin check, a foreign origin is not refused"""
    _use(client, _login(client).cookies[SESSION_COOKIE])
    foreign = {"Origin": "https://evil.example"}
    monkeypatch.setattr(settings, "ldap_user_web_password", RESET_SECRET)
    request = AsyncMock()
    monkeypatch.setattr(users_service, "request_password_reset", request)
    r = client.post("/users/reset_password", json={"login": "alice"}, headers=foreign)
    assert r.status_code == 202
    request.assert_awaited_once()
    r = _reset_confirm(client, settings, ldap, monkeypatch, headers=foreign)
    assert r.status_code == 200
    # the session of the cookie is revoked by the reset
    assert tokens.list("alice") == []


def test_admin_reset_by_session_checks_origin(client, tokens, ldap, monkeypatch):
    _use(client, _login_as(client, "admin").cookies[SESSION_COOKIE])
    r = _admin_reset(
        client, ldap, monkeypatch, headers={"Origin": "https://evil.example"}
    )
    assert r.status_code == 403
    ldap.reset_password.assert_not_called()
    r = _admin_reset(client, ldap, monkeypatch, headers={"Origin": "http://testserver"})
    assert r.status_code == 200
    ldap.reset_password.assert_called_once()


def test_deactivation_revokes_all(client, tokens, ldap, monkeypatch):
    from app.services import users_service as users_module

    monkeypatch.setattr(users_module, "_send", AsyncMock())
    ldap.is_user_admin.return_value = True
    _two_tokens(client, tokens)
    r = client.put(
        "/users/alice", json={"status": "inactive"}, headers=_basic("admin", "pw")
    )
    assert r.status_code == 200
    assert tokens.list("alice") == []


def test_profile_change_keeps_tokens(client, tokens, monkeypatch):
    from app.services import users_service as users_module

    monkeypatch.setattr(users_module, "_send", AsyncMock())
    _two_tokens(client, tokens)
    r = client.put("/user", json={"city": "Grenoble"}, headers=_basic("alice", "pw"))
    assert r.status_code == 200
    assert len(tokens.list("alice")) == 2


@pytest.mark.parametrize("path", ["/user", "/users/alice"])
def test_deletion_revokes_all(client, tokens, ldap, monkeypatch, path):
    from app.services import users_service as users_module

    monkeypatch.setattr(users_module, "_send", AsyncMock())
    ldap.is_user_admin.return_value = path != "/user"
    _two_tokens(client, tokens)
    headers = _basic("alice" if path == "/user" else "admin", "pw")
    assert client.delete(path, headers=headers).status_code == 200
    assert tokens.list("alice") == []


def test_deletion_revocation_failure_500(client, tokens, ldap, monkeypatch):
    from app.services import users_service as users_module

    monkeypatch.setattr(users_module, "_send", AsyncMock())

    def broken(login: str) -> int:
        raise OSError("disk full")

    monkeypatch.setattr(tokens, "revoke_all", broken)
    r = client.delete("/user", headers=_basic("alice", "pw"))
    assert r.status_code == 500
    assert "tokens" in r.json()["detail"]
