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
of a key (an email, a login, a client address) over a sliding window. The
keys kept are bounded. Once a table is full, the keys whose window is over
are dropped; then either the least recently hit keys are dropped too
(evict=True), or the table keeps its open windows and refuses new keys
(evict=False): an attacker can't push the counter of a victim out with new
keys, at the price of refusing new keys while the table is full.
"""

import logging
import math
import threading
import time
from collections import deque
from dataclasses import dataclass

logger = logging.getLogger(__name__)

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


@dataclass(frozen=True)
class Decision:
    """Outcome of a request: counted (allowed), over the limit of its key
    (retry_after seconds), or refused because the table is full."""

    allowed: bool
    retry_after: int | None = None
    full: bool = False


class RateLimit:
    """At most `limit` hits per key in `window` seconds."""

    def __init__(
        self,
        limit: int,
        window: float,
        max_keys: int = MAX_KEYS,
        evict: bool = False,
    ) -> None:
        self._limit = limit
        self._window = window
        self._max_keys = max_keys
        self._evict = evict
        self._hits: dict[str, deque[float]] = {}
        # No window of the table closes before this time: a full table is
        # not scanned again before it (a scan of a large table takes tens
        # of ms under the lock, a flood of new keys would repeat it)
        self._next_prune = 0.0
        self._lock = threading.Lock()

    def _prune(self, now: float) -> None:
        """Drop the keys whose window is over, when one may be"""
        if now < self._next_prune:
            return
        expired = [
            key
            for key, hits in self._hits.items()
            if not hits or now - hits[-1] >= self._window
        ]
        for key in expired:
            del self._hits[key]
        # The kept windows close at the earliest with the least recent last
        # hit; later hits only move it later
        self._next_prune = min(
            (hits[-1] + self._window for hits in self._hits.values() if hits),
            default=now,
        )

    def _room(self, key: str, now: float) -> bool:
        """Room for the key: kept already, or added after dropping the
        closed windows (and the least recently hit keys with evict)"""
        if key in self._hits or len(self._hits) < self._max_keys:
            return True
        self._prune(now)
        if len(self._hits) < self._max_keys:
            return True
        if not self._evict:
            return False
        while len(self._hits) >= self._max_keys:
            del self._hits[next(iter(self._hits))]
        return True

    def _retry_after(self, key: str, now: float) -> int | None:
        hits = self._hits.get(key)
        if hits is None:
            return None
        while hits and now - hits[0] >= self._window:
            hits.popleft()
        if len(hits) < self._limit:
            return None
        return max(1, math.ceil(self._window - (now - hits[0])))

    def acquire(self, key: str) -> Decision:
        """Count a request of the key when it is under its limit and the
        table has room for it"""
        now = time.monotonic()
        with self._lock:
            wait = self._retry_after(key, now)
            if wait is not None:
                return Decision(allowed=False, retry_after=wait)
            if not self._room(key, now):
                return Decision(allowed=False, full=True)
            # Most recently hit last: the first keys are the ones evicted
            hits = self._hits.pop(key, None) or deque()
            hits.append(now)
            self._hits[key] = hits
            return Decision(allowed=True)

    def clear(self) -> None:
        with self._lock:
            self._hits.clear()


class ThrottledWarning:
    """A warning logged at most once per `interval` seconds"""

    def __init__(self, interval: float = 60) -> None:
        self._interval = interval
        self._last: float | None = None
        self._lock = threading.Lock()

    def warn(self, message: str, *args: object) -> bool:
        now = time.monotonic()
        with self._lock:
            if self._last is not None and now - self._last < self._interval:
                return False
            self._last = now
        logger.warning(message, *args)
        return True

    def reset(self) -> None:
        with self._lock:
            self._last = None


# Keys of the request tables: enough for a flood of addresses and accounts,
# about 40-50 MB per full table and worker
REQUEST_MAX_KEYS = 50000

# Password reset requests (mails sent): by client address, and by account
# (the email or login asked, and the login found). Full of open windows: no
# mail, the same answer
RESET_REQUEST_BY_CLIENT = RateLimit(limit=20, window=3600, max_keys=REQUEST_MAX_KEYS)
RESET_REQUEST_BY_ACCOUNT = RateLimit(limit=3, window=3600, max_keys=REQUEST_MAX_KEYS)
# Confirmations (codes tried): by client address first, then by login. They
# evict their least recently hit keys: a flood of logins never blocks the
# confirmations, and the 256-bit code bounds the guesses anyway
RESET_CONFIRM_BY_CLIENT = RateLimit(limit=30, window=900, evict=True)
RESET_CONFIRM_BY_LOGIN = RateLimit(limit=10, window=900, evict=True)
# Warning of a full request table
RESET_TABLE_FULL = ThrottledWarning(60)


def clear_reset_limits() -> None:
    for limit in (
        RESET_REQUEST_BY_CLIENT,
        RESET_REQUEST_BY_ACCOUNT,
        RESET_CONFIRM_BY_CLIENT,
        RESET_CONFIRM_BY_LOGIN,
    ):
        limit.clear()
    RESET_TABLE_FULL.reset()
