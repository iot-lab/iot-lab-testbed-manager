# SPDX-FileCopyrightText: 2026 Inria
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Tests for TokensService."""

import json
import os
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec

from app.core.config import Settings, get_settings
from app.core.tokens import verify
from app.services.tokens_service import TokensService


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
def svc(settings: Settings) -> TokensService:
    return TokensService(settings)


def _create(
    svc: TokensService, name: str = "ci", expires: datetime | None = None
) -> tuple[str, dict]:
    return svc.create("alice", 1000, name, frozenset({"read"}), expires, "personal")


def test_create_list_without_value(svc: TokensService, settings: Settings) -> None:
    value, record = _create(svc)
    assert verify(value, settings).jti == record["jti"]
    records = svc.list("alice")
    assert [r["jti"] for r in records] == [record["jti"]]
    assert set(records[0]) == {
        "jti",
        "name",
        "scopes",
        "kind",
        "created",
        "expires",
        "last_used",
    }
    assert records[0]["name"] == "ci"
    assert records[0]["last_used"] is None
    stored = Path(settings.experiments_home_path) / "alice" / settings.tokens_file
    assert value not in stored.read_text()


def test_revoke_one(svc: TokensService, settings: Settings) -> None:
    value1, r1 = _create(svc, "one")
    value2, r2 = _create(svc, "two")
    assert svc.is_valid(verify(value1, settings))
    assert svc.revoke("alice", r1["jti"]) is True
    assert svc.revoke("alice", r1["jti"]) is False
    assert not svc.is_valid(verify(value1, settings))
    assert svc.is_valid(verify(value2, settings))
    assert [r["jti"] for r in svc.list("alice")] == [r2["jti"]]


def test_revoke_all(svc: TokensService, settings: Settings) -> None:
    value1, _ = _create(svc, "one")
    value2, _ = _create(svc, "two")
    assert svc.revoke_all("alice") == 2
    assert svc.revoke_all("alice") == 0
    assert not svc.is_valid(verify(value1, settings))
    assert not svc.is_valid(verify(value2, settings))
    assert svc.list("alice") == []


def test_never_listed_with_null_expires(svc: TokensService) -> None:
    _, record = _create(svc, expires=None)
    assert record["expires"] is None
    assert svc.list("alice")[0]["expires"] is None


def test_unknown_user_is_invalid(svc: TokensService, settings: Settings) -> None:
    value, _ = _create(svc)
    other = TokensService(settings.model_copy(update={"tokens_file": "other.json"}))
    assert not other.is_valid(verify(value, settings))
    assert svc.list("nobody") == []
    assert svc.revoke("nobody", "x") is False
    assert svc.revoke_all("nobody") == 0


def test_revocation_seen_by_another_instance(settings: Settings) -> None:
    one = TokensService(settings)
    two = TokensService(settings)
    value, record = _create(one)
    claims = verify(value, settings)
    assert two.is_valid(claims)
    assert one.revoke("alice", record["jti"])
    assert not two.is_valid(claims)


def test_touch_throttled(svc: TokensService, settings: Settings) -> None:
    value, _ = _create(svc)
    claims = verify(value, settings)
    path = Path(settings.experiments_home_path) / "alice" / settings.tokens_file
    svc.touch(claims)
    first = svc.list("alice")[0]["last_used"]
    assert first is not None
    mtime = path.stat().st_mtime_ns
    time.sleep(0.01)
    svc.touch(claims)
    assert path.stat().st_mtime_ns == mtime
    assert svc.list("alice")[0]["last_used"] == first


def test_touch_failure_does_not_raise(
    svc: TokensService, settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    value, _ = _create(svc)
    claims = verify(value, settings)

    def fail(*args: object, **kwargs: object) -> None:
        raise OSError("disk full")

    monkeypatch.setattr(svc, "_write", fail)
    svc.touch(claims)


def test_expired_records_pruned_on_write(
    svc: TokensService, settings: Settings
) -> None:
    _, old = _create(svc, "old", datetime.now(UTC) + timedelta(days=1))
    path = Path(settings.experiments_home_path) / "alice" / settings.tokens_file
    data = json.loads(path.read_text())
    data[0]["expires"] = (datetime.now(UTC) - timedelta(days=1)).isoformat()
    path.write_text(json.dumps(data))
    _, new = _create(svc, "new")
    assert [r["jti"] for r in svc.list("alice")] == [new["jti"]]
    assert old["jti"] not in path.read_text()


def test_revocation_seen_with_same_mtime(settings: Settings) -> None:
    one = TokensService(settings)
    two = TokensService(settings)
    value, record = _create(one)
    claims = verify(value, settings)
    path = Path(settings.experiments_home_path) / "alice" / settings.tokens_file
    assert two.is_valid(claims)
    before = path.stat().st_mtime_ns
    assert one.revoke("alice", record["jti"])
    os.utime(path, ns=(before, before))
    assert path.stat().st_mtime_ns == before
    assert not two.is_valid(claims)


def test_touch_once_per_hour_across_instances(settings: Settings) -> None:
    one = TokensService(settings)
    two = TokensService(settings)
    value, _ = _create(one)
    claims = verify(value, settings)
    path = Path(settings.experiments_home_path) / "alice" / settings.tokens_file
    one.touch(claims)
    first = one.list("alice")[0]["last_used"]
    mtime = path.stat().st_mtime_ns
    time.sleep(0.01)
    two.touch(claims)
    assert path.stat().st_mtime_ns == mtime
    assert two.list("alice")[0]["last_used"] == first


def test_expired_record_is_invalid(
    svc: TokensService, settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The record's expiry decides, not only the exp claim: a shortened
    record ends the token"""
    value, _ = _create(svc, expires=datetime.now(UTC) + timedelta(days=1))
    claims = verify(value, settings)
    assert svc.is_valid(claims)
    later = datetime.now(UTC) + timedelta(days=2)
    monkeypatch.setattr("app.services.tokens_service._now", lambda: later)
    assert not svc.is_valid(claims)


def test_never_expiring_record_is_valid(svc: TokensService, settings: Settings) -> None:
    value, _ = _create(svc)
    assert svc.is_valid(verify(value, settings))


def test_shorten(
    svc: TokensService, settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    value, record = _create(svc, expires=datetime.now(UTC) + timedelta(days=30))
    claims = verify(value, settings)
    assert svc.shorten("alice", record["jti"], 60)
    until = datetime.fromisoformat(svc.list("alice")[0]["expires"])
    left = (until - datetime.now(UTC)).total_seconds()
    assert 55 < left <= 60
    assert svc.is_valid(claims)
    # already shorter: not shortened again, nor lengthened
    assert not svc.shorten("alice", record["jti"], 60)
    assert not svc.shorten("alice", record["jti"], 120)
    assert svc.list("alice")[0]["expires"] == until.isoformat()
    assert not svc.shorten("alice", "unknown", 60)
    later = until + timedelta(seconds=1)
    monkeypatch.setattr("app.services.tokens_service._now", lambda: later)
    assert not svc.is_valid(claims)


def test_shorten_never_expiring(svc: TokensService) -> None:
    _, record = _create(svc)
    assert svc.shorten("alice", record["jti"], 60)
    assert svc.list("alice")[0]["expires"] is not None
    assert not svc.shorten("alice", record["jti"], 60)


@pytest.mark.parametrize("last_used", [12345, "2026-01-01T00:00:00", "not a date"])
def test_touch_rewrites_a_bad_last_used(
    svc: TokensService, settings: Settings, last_used: object
) -> None:
    value, _ = _create(svc)
    claims = verify(value, settings)
    path = Path(settings.experiments_home_path) / "alice" / settings.tokens_file
    data = json.loads(path.read_text())
    data[0]["last_used"] = last_used
    path.write_text(json.dumps(data))
    svc.touch(claims)
    written = svc.list("alice")[0]["last_used"]
    assert datetime.fromisoformat(written).tzinfo is not None


def test_touch_of_a_malformed_store_does_not_raise(
    svc: TokensService, settings: Settings
) -> None:
    value, _ = _create(svc)
    claims = verify(value, settings)
    path = Path(settings.experiments_home_path) / "alice" / settings.tokens_file
    path.write_text(json.dumps(["not a record"]))
    svc.touch(claims)
