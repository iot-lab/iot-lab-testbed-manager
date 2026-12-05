# SPDX-FileCopyrightText: 2026 Inria
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Rate limit of the password logins that issue a token (/auth/token,
/auth/session)

In memory, per uvicorn worker: with N workers a client gets at most N times
the limit, enough to slow down password guessing without a shared store.
The key is the pair of the login and the client address, so that a
classroom behind one address is not blocked by one of its users.
"""

import math
import threading
import time
from collections import deque
from functools import lru_cache

LOGIN_LIMIT = 10
LOGIN_WINDOW_SECONDS = 60.0
# Keys kept at most; past it, the keys without a recent call are dropped
MAX_KEYS = 10000


class RateLimiter:
    def __init__(self, limit: int, window: float, max_keys: int = MAX_KEYS) -> None:
        self._limit = limit
        self._window = window
        self._max_keys = max_keys
        self._calls: dict[tuple[str, str], deque[float]] = {}
        self._lock = threading.Lock()

    def _prune(self, now: float) -> None:
        for key in [k for k, c in self._calls.items() if now - c[-1] >= self._window]:
            del self._calls[key]

    def hit(self, key: tuple[str, str]) -> int:
        """Count a call; 0 when allowed, else the seconds to wait"""
        now = time.monotonic()
        with self._lock:
            calls = self._calls.get(key)
            if calls is None:
                if len(self._calls) >= self._max_keys:
                    self._prune(now)
                calls = self._calls[key] = deque()
            while calls and now - calls[0] >= self._window:
                calls.popleft()
            if len(calls) >= self._limit:
                return max(1, math.ceil(self._window - (now - calls[0])))
            calls.append(now)
            return 0

    def clear(self) -> None:
        with self._lock:
            self._calls.clear()


@lru_cache
def get_login_limiter() -> RateLimiter:
    return RateLimiter(LOGIN_LIMIT, LOGIN_WINDOW_SECONDS)
