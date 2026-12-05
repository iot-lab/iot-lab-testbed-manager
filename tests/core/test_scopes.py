# SPDX-FileCopyrightText: 2026 Inria
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Tests for the authentication by tokens and the scopes of the routes."""

import base64
import logging
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec
from fastapi.testclient import TestClient

from app.clients.ldap_client import LdapException
from app.core.config import Settings, get_settings
from app.core.deps import (
    get_destinations_service,
    get_experiment_service,
    get_experiments_service,
    get_firmware_service,
    get_ldap_client,
    get_profiles_service,
    get_tokens_service,
    get_users_service,
)
from app.core.scopes import DEFAULT_SCOPES, FORBIDDEN_IN_TOKENS, PERSONAL_SCOPES
from app.core.session import SESSION_COOKIE
from app.main import app
from app.schemas.user import User
from app.services.tokens_service import TokensService

_KEY = "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIOld alice@old"
_NEW_KEY = "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAINew alice@new"


def _pem() -> str:
    key = ec.generate_private_key(ec.SECP256R1())
    return key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    ).decode()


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
    ldap.is_user_admin.return_value = False
    return ldap


@pytest.fixture
def users_service() -> MagicMock:
    service = MagicMock()
    service.get_ssh_keys.return_value = User(login="alice", sshkeys=[_KEY])
    service.get_user.return_value = User(login="alice", status="active")
    service.modify_user = AsyncMock()
    return service


async def _of_bob(id: int, login: str, admin: bool) -> dict:
    """Experiment 7 of bob: refused to another user unless admin"""
    if login != "bob" and not admin:
        raise PermissionError(f"Experiment {id} is not yours")
    return {"id": id}


@pytest.fixture
def experiment_service() -> MagicMock:
    service = MagicMock()
    service.submit_experiment = AsyncMock(return_value={"id": 1})
    service.stop_experiment = AsyncMock(side_effect=_of_bob)
    service.get_experiment_wstoken = AsyncMock(side_effect=_of_bob)
    return service


@pytest.fixture
def client(
    settings: Settings,
    tokens: TokensService,
    ldap: MagicMock,
    users_service: MagicMock,
    experiment_service: MagicMock,
) -> Iterator[TestClient]:
    experiments = MagicMock()
    experiments.get_nodes = AsyncMock(return_value=[])
    profiles = MagicMock()
    profiles.get_profiles.return_value = []
    firmwares = MagicMock()
    firmwares.get_firmwares.return_value = []
    destinations = MagicMock()
    destinations.get_destinations.return_value = []
    destinations.test_destination = AsyncMock(return_value={"ok": True, "error": None})
    app.dependency_overrides.update(
        {
            get_settings: lambda: settings,
            get_tokens_service: lambda: tokens,
            get_ldap_client: lambda: ldap,
            get_users_service: lambda: users_service,
            get_experiments_service: lambda: experiments,
            get_experiment_service: lambda: experiment_service,
            get_profiles_service: lambda: profiles,
            get_firmware_service: lambda: firmwares,
            get_destinations_service: lambda: destinations,
        }
    )
    yield TestClient(app, raise_server_exceptions=False)
    app.dependency_overrides.clear()


def _token(
    tokens: TokensService,
    scopes: frozenset[str],
    kind: str = "personal",
    login: str = "alice",
) -> tuple[str, dict]:
    expires = datetime.now(UTC) + timedelta(days=7)
    return tokens.create(login, 20001, "ci", scopes, expires, kind)


def _bearer(value: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {value}"}


def _basic(login: str, password: str) -> dict[str, str]:
    raw = base64.b64encode(f"{login}:{password}".encode()).decode()
    return {"Authorization": f"Basic {raw}"}


def _submit(client: TestClient, headers: dict[str, str]):
    files = {"exp": ("exp.json", b'{"duration": 10, "nodes": []}', "application/json")}
    return client.post("/experiments", files=files, headers=headers)


def test_scope_sets():
    expected = {"read", "experiments", "profiles", "firmwares", "streaming"}
    assert DEFAULT_SCOPES == expected
    assert DEFAULT_SCOPES <= PERSONAL_SCOPES
    assert {"destinations", "ssh-keys:add", "admin"} <= PERSONAL_SCOPES
    assert FORBIDDEN_IN_TOKENS == {"account", "tokens"}
    assert not FORBIDDEN_IN_TOKENS & PERSONAL_SCOPES


def test_bearer_read_token_lists_nodes(client, tokens, ldap):
    value, _ = _token(tokens, frozenset({"read"}))
    r = client.get("/nodes", headers=_bearer(value))
    assert r.status_code == 200
    assert r.json() == {"items": []}
    ldap.bind_user.assert_not_called()


def test_bearer_read_token_cannot_submit(client, tokens):
    value, _ = _token(tokens, frozenset({"read"}))
    assert _submit(client, _bearer(value)).status_code == 403


def test_bearer_experiments_token_submits(client, tokens):
    value, _ = _token(tokens, frozenset({"experiments"}))
    assert _submit(client, _bearer(value)).status_code == 200


def test_destination_test_scope(client, tokens):
    path = "/user/streaming/destinations/mylab/test"
    value, _ = _token(tokens, frozenset({"read", "streaming"}))
    assert client.post(path, headers=_bearer(value)).status_code == 403
    value, _ = _token(tokens, frozenset({"destinations"}))
    r = client.post(path, headers=_bearer(value))
    assert r.status_code == 200
    assert r.json() == {"ok": True, "error": None}


def test_personal_token_never_gets_account(client, tokens):
    """A store record and a token claiming account: still refused"""
    value, _ = _token(tokens, frozenset({"read", "account", "tokens"}))
    r = client.put("/user", json={"email": "a@b.fr"}, headers=_bearer(value))
    assert r.status_code == 403


def test_session_cookie_has_every_right(client, tokens, users_service):
    value, _ = _token(tokens, frozenset(), kind="session")
    client.cookies.set(SESSION_COOKIE, value)
    r = client.put("/user", json={"email": "a@b.fr"})
    assert r.status_code == 200
    users_service.modify_user.assert_awaited_once()


def test_personal_token_refused_as_cookie(client, tokens):
    value, _ = _token(tokens, frozenset({"read"}))
    client.cookies.set(SESSION_COOKIE, value)
    r = client.get("/nodes")
    assert r.status_code == 401
    assert r.headers["WWW-Authenticate"] == 'Bearer error="invalid_token"'


def test_session_token_refused_as_bearer(client, tokens):
    value, _ = _token(tokens, frozenset(), kind="session")
    assert client.get("/nodes", headers=_bearer(value)).status_code == 401


def test_basic_password_unchanged(client, ldap):
    """One route per scope family, the answers of a password"""
    headers = _basic("alice", "secret")

    def get(path: str) -> int:
        return client.get(path, headers=headers).status_code

    assert get("/nodes") == 200
    assert _submit(client, headers).status_code == 200
    assert get("/monitoring") == 200
    assert get("/firmwares") == 200
    assert get("/user/streaming/destinations") == 200
    r = client.put("/user", json={"email": "a@b.fr"}, headers=headers)
    assert r.status_code == 200
    assert get("/users") == 403
    ldap.bind_user.assert_called_with("alice", "secret")


def test_basic_wrong_password_with_dots_goes_to_ldap(client, ldap):
    """A password with two dots that is not a token is a password"""
    ldap.bind_user.side_effect = LdapException("Authentication failed")
    r = client.get("/nodes", headers=_basic("alice", "a.b.c"))
    assert r.status_code == 401
    assert r.headers["WWW-Authenticate"] == "Basic"
    ldap.bind_user.assert_called_once_with("alice", "a.b.c")


def test_basic_password_field_token(client, tokens, ldap):
    value, _ = _token(tokens, frozenset({"read"}))
    r = client.get("/nodes", headers=_basic("alice", value))
    assert r.status_code == 200
    ldap.bind_user.assert_not_called()
    assert _submit(client, _basic("alice", value)).status_code == 403


def test_basic_token_of_another_login_401(client, tokens, ldap):
    value, _ = _token(tokens, frozenset({"read"}))
    r = client.get("/nodes", headers=_basic("bob", value))
    assert r.status_code == 401
    ldap.bind_user.assert_not_called()


def test_revoked_token_401(client, tokens):
    value, record = _token(tokens, frozenset({"read"}))
    assert client.get("/nodes", headers=_bearer(value)).status_code == 200
    tokens.revoke("alice", record["jti"])
    r = client.get("/nodes", headers=_bearer(value))
    assert r.status_code == 401
    assert r.headers["WWW-Authenticate"] == 'Bearer error="invalid_token"'


def test_garbage_bearer_401(client):
    r = client.get("/nodes", headers=_bearer("not-a-token"))
    assert r.status_code == 401
    assert r.headers["WWW-Authenticate"] == 'Bearer error="invalid_token"'


def test_no_credentials_401_basic(client):
    r = client.get("/nodes")
    assert r.status_code == 401
    assert r.headers["WWW-Authenticate"] == "Basic"


def test_inactive_account_token_401(client, tokens, ldap):
    ldap.get_user.return_value = User(login="alice", status="inactive")
    value, _ = _token(tokens, frozenset({"read"}))
    assert client.get("/nodes", headers=_bearer(value)).status_code == 401


def test_token_touches_last_used(client, tokens):
    value, _ = _token(tokens, frozenset({"read"}))
    client.get("/nodes", headers=_bearer(value))
    assert tokens.list("alice")[0]["last_used"] is not None


def test_ssh_keys_add_only_cannot_remove(client, tokens, users_service):
    value, _ = _token(tokens, frozenset({"ssh-keys:add"}))
    r = client.post("/user/keys", json={"sshkeys": [_NEW_KEY]}, headers=_bearer(value))
    assert r.status_code == 403
    users_service.set_ssh_keys.assert_not_called()


def test_ssh_keys_add_only_can_add(client, tokens, users_service):
    value, _ = _token(tokens, frozenset({"ssh-keys:add"}))
    r = client.post(
        "/user/keys", json={"sshkeys": [_KEY, _NEW_KEY]}, headers=_bearer(value)
    )
    assert r.status_code == 200
    users_service.set_ssh_keys.assert_called_once()


def test_ssh_keys_read_token_cannot_add(client, tokens):
    value, _ = _token(tokens, frozenset({"read"}))
    r = client.post(
        "/user/keys", json={"sshkeys": [_KEY, _NEW_KEY]}, headers=_bearer(value)
    )
    assert r.status_code == 403


def test_admin_route_needs_admin_scope(client, tokens, ldap):
    ldap.is_user_admin.return_value = True
    ldap.get_users.return_value = []
    value, _ = _token(tokens, frozenset({"read"}))
    assert client.get("/groups", headers=_bearer(value)).status_code == 403


@pytest.mark.parametrize("scopes", [{"experiments"}, {"experiments", "read"}])
def test_admin_token_without_admin_scope_has_no_admin_rights(
    client, tokens, ldap, experiment_service, scopes
):
    ldap.is_user_admin.return_value = True
    value, _ = _token(tokens, frozenset(scopes))
    assert client.delete("/experiments/7", headers=_bearer(value)).status_code == 403
    assert client.get("/experiments/7/token", headers=_bearer(value)).status_code == 403
    experiment_service.stop_experiment.assert_awaited_once_with(7, "alice", False)


def test_admin_token_with_admin_scope_is_admin(
    client, tokens, ldap, experiment_service
):
    ldap.is_user_admin.return_value = True
    value, _ = _token(tokens, frozenset({"experiments", "admin"}))
    assert client.delete("/experiments/7", headers=_bearer(value)).status_code == 200
    assert client.get("/experiments/7/token", headers=_bearer(value)).status_code == 200
    experiment_service.stop_experiment.assert_awaited_once_with(7, "alice", True)


def test_admin_password_is_admin(client, ldap, experiment_service):
    ldap.is_user_admin.return_value = True
    r = client.delete("/experiments/7", headers=_basic("alice", "secret"))
    assert r.status_code == 200
    experiment_service.stop_experiment.assert_awaited_once_with(7, "alice", True)


def _access_line(caplog) -> str:
    return [r.getMessage() for r in caplog.records if r.name == "app.access"][-1]


def test_access_log_scheme_basic(client, caplog):
    with caplog.at_level(logging.INFO, logger="app.access"):
        client.get("/nodes", headers=_basic("alice", "secret"))
    assert ' alice basic "testclient"' in _access_line(caplog)
    assert "secret" not in caplog.text


def test_access_log_scheme_basic_token(client, tokens, caplog):
    value, _ = _token(tokens, frozenset({"read"}))
    with caplog.at_level(logging.INFO, logger="app.access"):
        client.get("/nodes", headers=_basic("alice", value))
    assert ' alice basic-token "testclient"' in _access_line(caplog)
    assert value not in caplog.text


def test_access_log_scheme_bearer(client, tokens, caplog):
    value, _ = _token(tokens, frozenset({"read"}))
    with caplog.at_level(logging.INFO, logger="app.access"):
        client.get("/nodes", headers=_bearer(value))
    assert ' alice bearer "testclient"' in _access_line(caplog)
    assert value not in caplog.text


def test_access_log_scheme_cookie(client, tokens, caplog):
    value, _ = _token(tokens, frozenset(), kind="session")
    client.cookies.set(SESSION_COOKIE, value)
    with caplog.at_level(logging.INFO, logger="app.access"):
        client.get("/nodes")
    assert ' alice cookie "testclient"' in _access_line(caplog)
    assert value not in caplog.text


def test_access_log_cookie_and_bearer_logs_the_cookie(client, tokens, caplog):
    """The valid cookie decides (first in the order), not the header"""
    session, _ = _token(tokens, frozenset(), kind="session")
    bearer, _ = _token(tokens, frozenset({"read"}))
    client.cookies.set(SESSION_COOKIE, session)
    with caplog.at_level(logging.INFO, logger="app.access"):
        client.get("/nodes", headers=_bearer(bearer))
    assert ' alice cookie "testclient"' in _access_line(caplog)


def test_access_log_stale_cookie_and_bearer_logs_bearer(client, tokens, caplog):
    """A revoked cookie is ignored with a header: the Bearer decides"""
    session, record = _token(tokens, frozenset(), kind="session")
    tokens.revoke("alice", record["jti"])
    bearer, _ = _token(tokens, frozenset({"read"}))
    client.cookies.set(SESSION_COOKIE, session)
    with caplog.at_level(logging.INFO, logger="app.access"):
        r = client.get("/nodes", headers=_bearer(bearer))
    assert r.status_code == 200
    assert ' alice bearer "testclient"' in _access_line(caplog)


def test_access_log_refused_token_keeps_claimed_scheme(client, caplog):
    with caplog.at_level(logging.INFO, logger="app.access"):
        client.get("/nodes", headers=_bearer("not-a-token"))
    line = _access_line(caplog)
    assert '" 401 ' in line
    assert ' - bearer "testclient"' in line


def _create_users(client: TestClient, users_service: MagicMock, **kwargs):
    """POST /users (single account), the status the route gave it"""
    users_service.create_user = AsyncMock(
        side_effect=lambda user, **_: user.model_copy()
    )
    r = client.post("/users", json={"login": "carol", "email": "c@b.fr"}, **kwargs)
    assert r.status_code == 200
    return users_service.create_user.await_args.args[0].status


def test_admin_session_creates_active_accounts(client, tokens, ldap, users_service):
    """The portal of an admin creates accounts with its session cookie"""
    ldap.is_user_admin.return_value = True
    value, _ = _token(tokens, frozenset(), kind="session")
    client.cookies.set(SESSION_COOKIE, value)
    assert _create_users(client, users_service) == "active"
    users_service.create_users_bulk = AsyncMock(side_effect=lambda users: users)
    r = client.post("/users?nbusers=2", json={"login": "test"})
    assert r.status_code == 200
    assert [u["login"] for u in r.json()] == ["test1", "test2"]


def test_user_session_creates_inactive_account(client, tokens, ldap, users_service):
    value, _ = _token(tokens, frozenset(), kind="session")
    client.cookies.set(SESSION_COOKIE, value)
    assert _create_users(client, users_service) == "inactive"
    assert client.post("/users?nbusers=2", json={"login": "t"}).status_code == 405


def test_stale_session_signup_is_anonymous(client, tokens, ldap, users_service):
    """A revoked or garbage cookie on the signup path: anonymous, never 401"""
    ldap.is_user_admin.return_value = True
    value, record = _token(tokens, frozenset(), kind="session")
    tokens.revoke("alice", record["jti"])
    client.cookies.set(SESSION_COOKIE, value)
    assert _create_users(client, users_service) == "inactive"
    client.cookies.set(SESSION_COOKIE, "garbage")
    assert _create_users(client, users_service) == "inactive"


def test_admin_token_creates_accounts_with_admin_scope_only(
    client, tokens, ldap, users_service
):
    ldap.is_user_admin.return_value = True
    value, _ = _token(tokens, frozenset({"read", "admin"}))
    assert _create_users(client, users_service, headers=_bearer(value)) == "active"
    value, _ = _token(tokens, frozenset({"read"}))
    assert _create_users(client, users_service, headers=_bearer(value)) == "inactive"


def test_xhr_without_credentials_gets_no_basic_challenge(client, ldap):
    """The portal (X-Requested-With) never triggers the browser's Basic
    prompt; other clients keep the Basic challenge"""
    xhr = {"X-Requested-With": "XMLHttpRequest"}
    r = client.get("/nodes", headers=xhr)
    assert r.status_code == 401
    assert r.headers["WWW-Authenticate"] == "Bearer"
    ldap.bind_user.side_effect = LdapException("Authentication failed")
    r = client.get("/nodes", headers={**xhr, **_basic("alice", "wrong")})
    assert r.status_code == 401
    assert r.headers["WWW-Authenticate"] == "Bearer"
    r = client.get("/nodes", headers=_basic("alice", "wrong"))
    assert r.headers["WWW-Authenticate"] == "Basic"
    assert client.get("/nodes").headers["WWW-Authenticate"] == "Basic"


def test_xhr_keeps_the_bearer_error_challenge(client):
    r = client.get(
        "/nodes",
        headers={"X-Requested-With": "XMLHttpRequest", **_bearer("not-a-token")},
    )
    assert r.headers["WWW-Authenticate"] == 'Bearer error="invalid_token"'
