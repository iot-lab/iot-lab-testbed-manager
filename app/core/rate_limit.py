# SPDX-FileCopyrightText: 2026 Inria
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Rate limits, in memory, per uvicorn worker

Each worker counts its own requests: with N workers, a client gets at most
N times the limits, enough to slow down password guessing and to bound the
mails sent and the codes tried without a shared store.

LoginLimiter: the password logins that issue a token (/auth/token,
/auth/session). Two counters, both checked: per login (10 per minute,
whatever the address: password guessing on one account) and per client
address (60 per minute, whatever the login: one address spraying logins).
The address is the one uvicorn gives, from X-Forwarded-For of the trusted
proxies only (FORWARDED_ALLOW_IPS).

RateLimit: the anonymous password reset routes. A limit counts the requests
of a key (an email, a login, a client address) over a sliding window.
"""

import math
import threading
import time
from collections import deque

LOGIN_LIMIT = 10
ADDRESS_LIMIT = 60
WINDOW_SECONDS = 60.0
# Keys kept at most; past it, the keys without a recent call are dropped
MAX_KEYS = 10000


class RateLimiter:
    def __init__(self, limit: int, window: float, max_keys: int = MAX_KEYS) -> None:
        self._limit = limit
        self._window = window
        self._max_keys = max_keys
        self._calls: dict[str, deque[float]] = {}

    def _prune(self, now: float) -> None:
        for key in [k for k, c in self._calls.items() if now - c[-1] >= self._window]:
            del self._calls[key]

    def _recent(self, key: str, now: float) -> deque[float]:
        calls = self._calls.get(key)
        if calls is None:
            if len(self._calls) >= self._max_keys:
                self._prune(now)
            calls = self._calls[key] = deque()
        while calls and now - calls[0] >= self._window:
            calls.popleft()
        return calls

    def retry_after(self, key: str, now: float) -> int:
        """0 when a call is allowed, else the seconds to wait"""
        calls = self._recent(key, now)
        if len(calls) < self._limit:
            return 0
        return max(1, math.ceil(self._window - (now - calls[0])))

    def record(self, key: str, now: float) -> None:
        self._recent(key, now).append(now)

    def clear(self) -> None:
        self._calls.clear()


class LoginLimiter:
    def __init__(self) -> None:
        self._logins = RateLimiter(LOGIN_LIMIT, WINDOW_SECONDS)
        self._addresses = RateLimiter(ADDRESS_LIMIT, WINDOW_SECONDS)
        self._lock = threading.Lock()

    def hit(self, login: str, address: str) -> int:
        """Count a login attempt; 0 when allowed, else the seconds to wait
        (the attempt is then not counted)"""
        now = time.monotonic()
        key = login.lower()
        with self._lock:
            wait = max(
                self._logins.retry_after(key, now),
                self._addresses.retry_after(address, now),
            )
            if wait:
                return wait
            self._logins.record(key, now)
            self._addresses.record(address, now)
            return 0

    def clear(self) -> None:
        with self._lock:
            self._logins.clear()
            self._addresses.clear()


_limiter = LoginLimiter()


def get_login_limiter() -> LoginLimiter:
    return _limiter


class RateLimit:
    """At most `limit` hits per key in `window` seconds."""

    def __init__(self, limit: int, window: float, max_keys: int = MAX_KEYS) -> None:
        self._limit = limit
        self._window = window
        self._max_keys = max_keys
        self._hits: dict[str, deque[float]] = {}
        self._lock = threading.Lock()

    def _prune(self, now: float) -> None:
        """Drop the keys whose window is over"""
        expired = [
            key
            for key, hits in self._hits.items()
            if not hits or now - hits[-1] >= self._window
        ]
        for key in expired:
            del self._hits[key]

    def _full(self, key: str, now: float) -> bool:
        """No room for a new key, once the closed windows are dropped"""
        if key in self._hits or len(self._hits) < self._max_keys:
            return False
        self._prune(now)
        return len(self._hits) >= self._max_keys

    def retry_after(self, key: str) -> int | None:
        """Seconds to wait when the key is over its limit, or when it is new
        and no key can be added; else None"""
        now = time.monotonic()
        with self._lock:
            if self._full(key, now):
                closes = min(hits[-1] for hits in self._hits.values())
                return max(1, math.ceil(self._window - (now - closes)))
            hits = self._hits.get(key)
            if hits is None:
                return None
            while hits and now - hits[0] >= self._window:
                hits.popleft()
            if len(hits) < self._limit:
                return None
            return max(1, math.ceil(self._window - (now - hits[0])))

    def hit(self, key: str) -> None:
        """Count a request of the key; not counted when no key can be added
        (retry_after refuses it)"""
        now = time.monotonic()
        with self._lock:
            if self._full(key, now):
                return
            self._hits.setdefault(key, deque()).append(now)

    def clear(self) -> None:
        with self._lock:
            self._hits.clear()


# Password reset: requests (mails sent) by account identifier and by client
# address, confirmations (codes tried) by login
RESET_REQUEST_BY_ACCOUNT = RateLimit(limit=3, window=3600)
RESET_REQUEST_BY_CLIENT = RateLimit(limit=20, window=3600)
RESET_CONFIRM_BY_LOGIN = RateLimit(limit=10, window=900)


def clear_reset_limits() -> None:
    for limit in (
        RESET_REQUEST_BY_ACCOUNT,
        RESET_REQUEST_BY_CLIENT,
        RESET_CONFIRM_BY_LOGIN,
    ):
        limit.clear()
