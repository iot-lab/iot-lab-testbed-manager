# SPDX-FileCopyrightText: 2026 Inria
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Valid tokens of each user

One JSON file per user (settings.tokens_file in the user directory of
experiments_home_path) lists the valid tokens: a token whose jti is absent
from the file is revoked. The file never contains a token value. Every
uvicorn worker reads the file at each check, so a revocation
written by one worker is seen by the others at their next request.
"""

import fcntl
import json
import logging
import os
import tempfile
import time
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path

from app.core.config import Settings
from app.core.tokens import TokenClaims, issue

logger = logging.getLogger(__name__)

TOUCH_INTERVAL_SECONDS = 3600


def _now() -> datetime:
    return datetime.now(UTC)


def _parse(value: str) -> datetime:
    return datetime.fromisoformat(value)


class TokensService:
    def __init__(self, settings: Settings):
        self._settings = settings
        # jti -> time.monotonic() of the last write of last_used
        self._touched: dict[str, float] = {}

    def _file(self, login: str) -> Path:
        return (
            Path(self._settings.experiments_home_path)
            / login
            / self._settings.tokens_file
        )

    def _read(self, login: str) -> list[dict]:
        f = self._file(login)
        try:
            return json.loads(f.read_text())
        except FileNotFoundError:
            return []

    def _write(self, login: str, records: list[dict]) -> None:
        f = self._file(login)
        f.parent.mkdir(parents=True, exist_ok=True)
        # written to a private file, then renamed: never a partial file
        fd, tmp = tempfile.mkstemp(dir=f.parent, prefix=f".{f.name}.")
        try:
            with os.fdopen(fd, "w") as out:
                json.dump(records, out)
            os.replace(tmp, f)
        except BaseException:
            Path(tmp).unlink(missing_ok=True)
            raise

    @contextmanager
    def _locked(self, login: str) -> Iterator[None]:
        """Serialize the read-modify-write of the workers (a touch must not
        undo a revocation)"""
        f = self._file(login)
        f.parent.mkdir(parents=True, exist_ok=True)
        with open(f.parent / f".{f.name}.lock", "w") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            yield

    @staticmethod
    def _live(records: list[dict]) -> list[dict]:
        now = _now().isoformat()
        return [r for r in records if r["expires"] is None or r["expires"] > now]

    def create(
        self,
        login: str,
        uid: int,
        name: str,
        scopes: frozenset[str],
        expires: datetime | None,
        kind: str,
        auth_time: int | None = None,
    ) -> tuple[str, dict]:
        """A new token; auth_time (default now) is the time of the password
        login, kept by the renewals of a session"""
        now = _now()
        claims = TokenClaims(
            sub=login,
            uid=uid,
            scopes=scopes,
            jti=str(uuid.uuid4()),
            kind=kind,
            name=name,
            iat=int(now.timestamp()),
            exp=int(expires.timestamp()) if expires is not None else None,
            auth_time=int(now.timestamp()) if auth_time is None else auth_time,
        )
        value = issue(claims, self._settings)
        record = {
            "jti": claims.jti,
            "name": name,
            "scopes": sorted(scopes),
            "kind": kind,
            "created": now.isoformat(),
            "expires": (expires.astimezone(UTC).isoformat() if expires else None),
            "last_used": None,
        }
        with self._locked(login):
            self._write(login, [*self._live(self._read(login)), record])
        return value, dict(record)

    def list(self, login: str) -> list[dict]:
        return self._live(self._read(login))

    def revoke(self, login: str, jti: str) -> bool:
        with self._locked(login):
            records = self._read(login)
            kept = [r for r in records if r["jti"] != jti]
            if len(kept) == len(records):
                return False
            self._write(login, self._live(kept))
        self._touched.pop(jti, None)
        return True

    def shorten(self, login: str, jti: str, seconds: float) -> bool:
        """Make a token expire in `seconds` when it expires later (or
        never); False when it is unknown or already expires by then. Atomic:
        of concurrent calls on one token, one only returns True (the time
        is taken under the lock, so a later call never has an earlier
        limit)."""
        with self._locked(login):
            until = _now() + timedelta(seconds=seconds)
            records = self._read(login)
            for r in records:
                if r["jti"] != jti:
                    continue
                if r["expires"] is not None and _parse(r["expires"]) <= until:
                    return False
                r["expires"] = until.astimezone(UTC).isoformat()
                self._write(login, self._live(records))
                return True
        return False

    def revoke_all(self, login: str) -> int:
        with self._locked(login):
            records = self._read(login)
            if not records:
                return 0
            self._write(login, [])
        for r in records:
            self._touched.pop(r["jti"], None)
        return len(records)

    def is_valid(self, claims: TokenClaims) -> bool:
        """Read the file at each call: a cache keyed on the mtime can miss a
        revocation written in the same mtime tick as the previous write.
        The record's expiry counts besides the exp claim: a renewed session
        is shortened in the store only."""
        now = _now()
        try:
            return any(
                r["jti"] == claims.jti
                and (r["expires"] is None or _parse(r["expires"]) > now)
                for r in self._read(claims.sub)
            )
        except (OSError, ValueError, KeyError, TypeError):
            logger.warning("Tokens of %s can't be read", claims.sub)
            return False

    @staticmethod
    def _recent(last_used: str | None) -> bool:
        """Touched within the hour; False when last_used is missing or not
        an aware ISO date (the touch writes a valid one)"""
        if last_used is None:
            return False
        try:
            age = _now() - datetime.fromisoformat(last_used)
        except (TypeError, ValueError):
            return False
        return age.total_seconds() < TOUCH_INTERVAL_SECONDS

    def touch(self, claims: TokenClaims) -> None:
        """Set last_used, at most once per hour per token; never raises"""
        last = self._touched.get(claims.jti)
        if last is not None and time.monotonic() - last < TOUCH_INTERVAL_SECONDS:
            return
        try:
            with self._locked(claims.sub):
                records = self._read(claims.sub)
                for r in records:
                    if r["jti"] == claims.jti:
                        if self._recent(r["last_used"]):
                            break
                        r["last_used"] = _now().isoformat()
                        self._write(claims.sub, self._live(records))
                        break
            self._touched[claims.jti] = time.monotonic()
        except (OSError, ValueError, KeyError, TypeError) as exc:
            logger.warning(
                "last_used of a token of %s not written: %s", claims.sub, exc
            )
