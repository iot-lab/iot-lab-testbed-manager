# SPDX-FileCopyrightText: 2026 Inria
# SPDX-License-Identifier: AGPL-3.0-or-later

"""ES256 tokens of the users: personal tokens and portal session."""

import base64
import logging
from dataclasses import dataclass
from functools import lru_cache

import jwt
from cryptography.exceptions import UnsupportedAlgorithm
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec

from app.core.config import Settings

logger = logging.getLogger(__name__)

AUDIENCE = "iotlab-api"
LEEWAY_SECONDS = 60


class InvalidToken(Exception):
    """The token is missing, malformed, expired or not signed by this API."""


@dataclass(frozen=True)
class TokenClaims:
    sub: str
    uid: int
    scopes: frozenset[str]
    jti: str
    kind: str  # "personal" or "session"
    name: str
    iat: int
    exp: int | None
    auth_time: int


@lru_cache(maxsize=8)
def _load_key(pem: str) -> ec.EllipticCurvePrivateKey | None:
    """Load the private key, None when empty or not loadable."""
    if not pem.strip():
        return None
    try:
        key = serialization.load_pem_private_key(
            pem.replace("\\n", "\n").encode(), password=None
        )
    except (ValueError, TypeError, UnsupportedAlgorithm) as exc:
        logger.error("JWT_PRIVATE_KEY cannot be loaded, tokens disabled: %s", exc)
        return None
    if not isinstance(key, ec.EllipticCurvePrivateKey) or not isinstance(
        key.curve, ec.SECP256R1
    ):
        logger.error("JWT_PRIVATE_KEY is not a P-256 key, tokens disabled")
        return None
    return key


def _key(settings: Settings) -> ec.EllipticCurvePrivateKey:
    key = _load_key(settings.jwt_private_key)
    if key is None:
        raise InvalidToken("tokens are disabled")
    return key


def check_key(settings: Settings) -> bool:
    """Load the key (logging an error when it is not usable); True if enabled."""
    return _load_key(settings.jwt_private_key) is not None


def issue(claims: TokenClaims, settings: Settings) -> str:
    key = _key(settings)
    payload: dict[str, object] = {
        "iss": settings.jwt_issuer,
        "aud": AUDIENCE,
        "sub": claims.sub,
        "uid": claims.uid,
        "scope": " ".join(sorted(claims.scopes)),
        "jti": claims.jti,
        "kind": claims.kind,
        "name": claims.name,
        "iat": claims.iat,
        "auth_time": claims.auth_time,
    }
    if claims.exp is not None:
        payload["exp"] = claims.exp
    return jwt.encode(
        payload, key, algorithm="ES256", headers={"kid": settings.jwt_key_id}
    )


def verify(value: str, settings: Settings) -> TokenClaims:
    key = _key(settings)
    try:
        data = jwt.decode(
            value,
            key.public_key(),
            algorithms=["ES256"],
            audience=AUDIENCE,
            issuer=settings.jwt_issuer,
            leeway=LEEWAY_SECONDS,
            options={"require": ["sub", "jti", "iat"]},
        )
        return TokenClaims(
            sub=str(data["sub"]),
            uid=int(data["uid"]),
            scopes=frozenset(str(data.get("scope", "")).split()),
            jti=str(data["jti"]),
            kind=str(data["kind"]),
            name=str(data.get("name", "")),
            iat=int(data["iat"]),
            exp=int(data["exp"]) if "exp" in data else None,
            auth_time=int(data["auth_time"]),
        )
    except (jwt.PyJWTError, KeyError, TypeError, ValueError) as exc:
        raise InvalidToken(str(exc)) from exc


def _b64(number: int) -> str:
    raw = number.to_bytes(32, "big")
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()


def jwks(settings: Settings) -> dict[str, list[dict[str, str]]]:
    """Public key set; empty when tokens are disabled."""
    key = _load_key(settings.jwt_private_key)
    if key is None:
        return {"keys": []}
    numbers = key.public_key().public_numbers()
    return {
        "keys": [
            {
                "kty": "EC",
                "crv": "P-256",
                "alg": "ES256",
                "use": "sig",
                "kid": settings.jwt_key_id,
                "x": _b64(numbers.x),
                "y": _b64(numbers.y),
            }
        ]
    }
