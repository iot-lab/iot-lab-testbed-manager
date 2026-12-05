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


def test_keys_bounded():
    limit = RateLimit(limit=1, window=60, max_keys=3)
    with patch("app.core.rate_limit.time.monotonic", return_value=0.0):
        for key in "abc":
            limit.hit(key)
    with patch("app.core.rate_limit.time.monotonic", return_value=30.0):
        limit.hit("d")
        # Nothing expired: the oldest key dropped
        assert limit.retry_after("a") is None
        assert limit.retry_after("b") == 30
    with patch("app.core.rate_limit.time.monotonic", return_value=70.0):
        limit.hit("e")
        # b and c expired, dropped
        assert limit.retry_after("d") == 20
        assert limit.retry_after("e") == 60


def test_clear():
    limit = RateLimit(limit=1, window=60)
    limit.hit("a")
    assert limit.retry_after("a") is not None
    limit.clear()
    assert limit.retry_after("a") is None
