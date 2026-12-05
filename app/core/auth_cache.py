# SPDX-FileCopyrightText: 2026 Inria
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Process-wide cache of the authentications and admin checks.

Every API request carries HTTP Basic credentials, checked against LDAP: a
connection to bind as the user, another to read the user entry, a third
for the admin group on admin routes. A client polling its experiment (the
CLI waits for Running with a request every 5 s) repeated all of it each
time: under 500 such clients, a quarter of the testbed manager's CPU went
to LDAP (benchmarks of 2026-10-27).

A successful authentication is kept for a short time, keyed by the login
and a keyed hash of the password: a changed password, a deactivated account
or a removed admin right takes effect after at most that time. Failed
authentications are never cached.
"""

import hashlib
import os
import threading
import time
from functools import lru_cache
from typing import Generic, TypeVar

from app.core.config import get_settings
from app.schemas.user import User

# Default time-to-live of an entry, seconds; 0 disables the cache
DEFAULT_TTL_SECONDS = 30
# Bound on the entries kept (one per active login)
MAX_ENTRIES = 10000

T = TypeVar("T")


class _TtlCache(Generic[T]):
    """Thread-safe mapping with a time-to-live (the authentication runs in
    the threadpool of FastAPI's sync dependencies)."""

    def __init__(self, ttl_seconds: float, max_entries: int = MAX_ENTRIES) -> None:
        self._ttl = ttl_seconds
        self._max = max_entries
        self._data: dict[tuple, tuple[float, T]] = {}
        self._lock = threading.Lock()

    def get(self, key: tuple) -> T | None:
        if self._ttl <= 0:
            return None
        with self._lock:
            entry = self._data.get(key)
            if entry is None:
                return None
            stored_at, value = entry
            if time.monotonic() - stored_at >= self._ttl:
                del self._data[key]
                return None
            return value

    def put(self, key: tuple, value: T) -> None:
        if self._ttl <= 0:
            return
        with self._lock:
            # Put after a miss only: the entries are in the order of their
            # time, the first one the oldest
            self._data.pop(key, None)
            if len(self._data) >= self._max:
                del self._data[next(iter(self._data))]
            self._data[key] = (time.monotonic(), value)

    def clear(self) -> None:
        with self._lock:
            self._data.clear()


class AuthCache:
    """Authenticated users and admin checks, for a short time."""

    def __init__(self, ttl_seconds: float = DEFAULT_TTL_SECONDS) -> None:
        # Random per process: the cache never holds a reusable password hash
        self._key = os.urandom(32)
        self._users: _TtlCache[User] = _TtlCache(ttl_seconds)
        self._admins: _TtlCache[bool] = _TtlCache(ttl_seconds)
        # Users of the tokens, by login and jti: apart from the passwords,
        # so that a jti sent as a password never matches
        self._token_users: _TtlCache[User] = _TtlCache(ttl_seconds)

    def _credentials_key(self, login: str, password: str) -> tuple:
        digest = hashlib.blake2b(password.encode(), key=self._key).digest()
        return (login, digest)

    def get_user(self, login: str, password: str) -> User | None:
        return self._users.get(self._credentials_key(login, password))

    def put_user(self, login: str, password: str, user: User) -> None:
        self._users.put(self._credentials_key(login, password), user)

    def get_token_user(self, login: str, jti: str) -> User | None:
        return self._token_users.get((login, jti))

    def put_token_user(self, login: str, jti: str, user: User) -> None:
        self._token_users.put((login, jti), user)

    def get_admin(self, login: str) -> bool | None:
        return self._admins.get((login,))

    def put_admin(self, login: str, is_admin: bool) -> None:
        self._admins.put((login,), is_admin)

    def clear(self) -> None:
        self._users.clear()
        self._admins.clear()
        self._token_users.clear()


@lru_cache
def get_auth_cache() -> AuthCache:
    """The cache of this process, its TTL from the settings."""
    return AuthCache(get_settings().auth_cache_seconds)
