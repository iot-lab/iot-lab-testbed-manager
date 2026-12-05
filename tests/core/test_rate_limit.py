# SPDX-FileCopyrightText: 2026 Inria
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Rate limits of the anonymous routes"""

from unittest.mock import patch

from app.core.rate_limit import RateLimit


def test_limit_then_retry_after():
    limit = RateLimit(limit=2, window=60)
    with patch("app.core.rate_limit.time.monotonic", return_value=100.0):
        assert limit.retry_after("a") is None
        limit.hit("a")
        assert limit.retry_after("a") is None
        limit.hit("a")
        assert limit.retry_after("a") == 60
        assert limit.retry_after("b") is None
    with patch("app.core.rate_limit.time.monotonic", return_value=130.0):
        assert limit.retry_after("a") == 30
    with patch("app.core.rate_limit.time.monotonic", return_value=160.0):
        assert limit.retry_after("a") is None


def test_open_windows_never_evicted():
    limit = RateLimit(limit=1, window=60, max_keys=3)
    with patch("app.core.rate_limit.time.monotonic", return_value=0.0):
        limit.hit("victim")
        for key in "ab":
            limit.hit(key)
    with patch("app.core.rate_limit.time.monotonic", return_value=30.0):
        # Full of open windows: a new key is refused, not counted, and the
        # victim keeps its counter
        assert limit.retry_after("new") == 30
        limit.hit("new")
        assert limit.retry_after("victim") == 30
        assert limit.retry_after("new") == 30
    with patch("app.core.rate_limit.time.monotonic", return_value=70.0):
        # The windows closed: dropped, room for new keys
        assert limit.retry_after("new") is None
        limit.hit("new")
        assert limit.retry_after("new") == 60
        assert limit.retry_after("victim") is None


def test_refused_new_key_waits_for_the_first_window_to_close():
    limit = RateLimit(limit=5, window=60, max_keys=2)
    with patch("app.core.rate_limit.time.monotonic", return_value=0.0):
        limit.hit("a")
    with patch("app.core.rate_limit.time.monotonic", return_value=20.0):
        limit.hit("b")
        limit.hit("a")
        # a was hit last at 20, b at 20: both close at 80
        assert limit.retry_after("c") == 60


def test_clear():
    limit = RateLimit(limit=1, window=60)
    limit.hit("a")
    assert limit.retry_after("a") is not None
    limit.clear()
    assert limit.retry_after("a") is None
