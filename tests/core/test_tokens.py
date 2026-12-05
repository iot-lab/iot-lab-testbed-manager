# SPDX-FileCopyrightText: 2026 Inria
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Tests for the signing and checking of the ES256 tokens."""

import base64
import hashlib
import hmac
import json
import time

import jwt
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec

from app.core.config import Settings, get_settings
from app.core.tokens import InvalidToken, TokenClaims, issue, jwks, verify


def _pem() -> str:
    key = ec.generate_private_key(ec.SECP256R1())
    return key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    ).decode()


@pytest.fixture
def settings() -> Settings:
    return get_settings().model_copy(update={"jwt_private_key": _pem()})


def _b64json(value: dict[str, object]) -> str:
    return base64.urlsafe_b64encode(json.dumps(value).encode()).rstrip(b"=").decode()


def _claims(exp: int | None, iat: int | None = None) -> TokenClaims:
    now = int(time.time())
    return TokenClaims(
        sub="alice",
        uid=20001,
        scopes=frozenset({"experiments", "nodes"}),
        jti="abc",
        kind="personal",
        name="ci",
        iat=iat if iat is not None else now,
        exp=exp,
        auth_time=now,
    )


def _raw(settings: Settings, **overrides: object) -> str:
    now = int(time.time())
    payload: dict[str, object] = {
        "sub": "alice",
        "jti": "abc",
        "iat": now,
        "iss": settings.jwt_issuer,
        "aud": "iotlab-api",
    }
    payload.update(overrides)
    key = serialization.load_pem_private_key(
        settings.jwt_private_key.encode(), password=None
    )
    return jwt.encode(payload, key, algorithm="ES256")  # type: ignore[arg-type]


def test_issue_verify_roundtrip(settings: Settings) -> None:
    claims = _claims(int(time.time()) + 3600)
    assert verify(issue(claims, settings), settings) == claims


def test_never_token_has_no_exp(settings: Settings) -> None:
    token = issue(_claims(None), settings)
    assert "exp" not in jwt.decode(token, options={"verify_signature": False})
    assert verify(token, settings).exp is None


def test_expired_refused(settings: Settings) -> None:
    token = issue(_claims(int(time.time()) - 61), settings)
    with pytest.raises(InvalidToken):
        verify(token, settings)


def test_leeway_60s(settings: Settings) -> None:
    token = issue(_claims(int(time.time()) - 30), settings)
    assert verify(token, settings).sub == "alice"


def test_wrong_audience_refused(settings: Settings) -> None:
    with pytest.raises(InvalidToken):
        verify(_raw(settings, aud="other"), settings)


def test_wrong_issuer_refused(settings: Settings) -> None:
    with pytest.raises(InvalidToken):
        verify(_raw(settings, iss="https://evil.example"), settings)


def test_hs256_refused(settings: Settings) -> None:
    public_pem = jwks_public_pem(settings)
    payload = {
        "sub": "alice",
        "jti": "abc",
        "iat": int(time.time()),
        "iss": settings.jwt_issuer,
        "aud": "iotlab-api",
    }
    # PyJWT refuses to sign with a PEM secret, so the token is built by hand
    header = {"alg": "HS256", "typ": "JWT", "kid": settings.jwt_key_id}
    signing_input = f"{_b64json(header)}.{_b64json(payload)}"
    mac = hmac.new(public_pem.encode(), signing_input.encode(), hashlib.sha256)
    signature = base64.urlsafe_b64encode(mac.digest()).rstrip(b"=").decode()
    token = f"{signing_input}.{signature}"
    with pytest.raises(InvalidToken):
        verify(token, settings)


def jwks_public_pem(settings: Settings) -> str:
    key = serialization.load_pem_private_key(
        settings.jwt_private_key.encode(), password=None
    )
    return (
        key.public_key()  # type: ignore[union-attr]
        .public_bytes(
            serialization.Encoding.PEM,
            serialization.PublicFormat.SubjectPublicKeyInfo,
        )
        .decode()
    )


def test_alg_none_refused(settings: Settings) -> None:
    payload = {
        "sub": "alice",
        "jti": "abc",
        "iat": int(time.time()),
        "iss": settings.jwt_issuer,
        "aud": "iotlab-api",
    }
    token = jwt.encode(payload, None, algorithm="none")
    with pytest.raises(InvalidToken):
        verify(token, settings)


def test_jwks_has_kid_and_no_private_part(settings: Settings) -> None:
    keys = jwks(settings)["keys"]
    assert len(keys) == 1
    assert keys[0]["kid"] == settings.jwt_key_id
    assert keys[0]["alg"] == "ES256"
    assert keys[0]["use"] == "sig"
    assert "d" not in keys[0]


def test_escaped_newlines_key(settings: Settings) -> None:
    one_line = settings.jwt_private_key.strip().replace("\n", "\\n")
    escaped = settings.model_copy(update={"jwt_private_key": one_line})
    assert verify(issue(_claims(None), escaped), escaped).uid == 20001


def test_disabled_without_key() -> None:
    disabled = get_settings().model_copy(update={"jwt_private_key": ""})
    with pytest.raises(InvalidToken):
        issue(_claims(None), disabled)
    with pytest.raises(InvalidToken):
        verify("a.b.c", disabled)
    assert jwks(disabled) == {"keys": []}


def test_bad_key_behaves_as_disabled() -> None:
    bad = get_settings().model_copy(update={"jwt_private_key": "not a key"})
    with pytest.raises(InvalidToken):
        verify("a.b.c", bad)


def test_unsupported_key_algorithm_disables_tokens(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A key of an algorithm cryptography can't load: tokens disabled, the
    server starts"""
    from cryptography.exceptions import UnsupportedAlgorithm

    from app.core import tokens

    def unsupported(*args: object, **kwargs: object) -> None:
        raise UnsupportedAlgorithm("unsupported")

    monkeypatch.setattr(tokens.serialization, "load_pem_private_key", unsupported)
    tokens._load_key.cache_clear()
    settings = get_settings().model_copy(update={"jwt_private_key": "x-unsupported"})
    try:
        assert tokens.check_key(settings) is False
    finally:
        tokens._load_key.cache_clear()
