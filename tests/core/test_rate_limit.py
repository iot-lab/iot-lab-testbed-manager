# SPDX-FileCopyrightText: 2026 Inria
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Rate limits of the anonymous routes"""

import logging
from unittest.mock import patch

from app.core.rate_limit import Decision, RateLimit, ThrottledWarning

_CLOCK = "app.core.rate_limit.time.monotonic"


def test_limit_then_retry_after():
    limit = RateLimit(limit=2, window=60)
    with patch(_CLOCK, return_value=100.0):
        assert limit.acquire("a") == Decision(allowed=True)
        assert limit.acquire("a") == Decision(allowed=True)
        assert limit.acquire("a") == Decision(allowed=False, retry_after=60)
        assert limit.acquire("b").allowed
    with patch(_CLOCK, return_value=130.0):
        assert limit.acquire("a") == Decision(allowed=False, retry_after=30)
    with patch(_CLOCK, return_value=160.0):
        assert limit.acquire("a").allowed


def test_open_windows_never_evicted():
    limit = RateLimit(limit=1, window=60, max_keys=3)
    with patch(_CLOCK, return_value=0.0):
        for key in ("victim", "a", "b"):
            assert limit.acquire(key).allowed
    with patch(_CLOCK, return_value=30.0):
        # Full of open windows: a new key is refused and not counted, the
        # victim keeps its counter
        assert limit.acquire("new") == Decision(allowed=False, full=True)
        assert limit.acquire("victim") == Decision(allowed=False, retry_after=30)
    with patch(_CLOCK, return_value=70.0):
        # The windows closed: dropped, room for new keys
        assert limit.acquire("new").allowed
        assert limit.acquire("victim").allowed


def test_evict_drops_the_least_recently_hit_keys():
    limit = RateLimit(limit=1, window=60, max_keys=3, evict=True)
    with patch(_CLOCK, return_value=0.0):
        for key in ("a", "b", "c"):
            assert limit.acquire(key).allowed
        # a is over its limit: refused, and not moved
        assert not limit.acquire("a").allowed
    with patch(_CLOCK, return_value=10.0):
        assert limit.acquire("d").allowed
        # a, the oldest, was dropped; b and c kept
        assert limit.acquire("a").allowed
        assert not limit.acquire("c").allowed
        assert not limit.acquire("d").allowed


def test_clear():
    limit = RateLimit(limit=1, window=60)
    limit.acquire("a")
    assert not limit.acquire("a").allowed
    limit.clear()
    assert limit.acquire("a").allowed


def test_throttled_warning(caplog):
    warning = ThrottledWarning(60)
    with caplog.at_level(logging.WARNING, logger="app.core.rate_limit"):
        with patch(_CLOCK, return_value=0.0):
            assert warning.warn("full %s", "x")
            assert not warning.warn("full %s", "x")
        with patch(_CLOCK, return_value=59.0):
            assert not warning.warn("full %s", "x")
        with patch(_CLOCK, return_value=60.0):
            assert warning.warn("full %s", "x")
        warning.reset()
        assert warning.warn("full %s", "x")
    assert [r.message for r in caplog.records] == ["full x"] * 3


class _CountingDict(dict):
    """The keys of a table, counting its scans"""

    scans = 0

    def items(self):
        type(self).scans += 1
        return super().items()


def test_full_table_scanned_once_until_a_window_closes():
    limit = RateLimit(limit=1, window=60, max_keys=1000)
    with patch(_CLOCK, return_value=0.0):
        for index in range(1000):
            assert limit.acquire(f"k{index}").allowed
    limit._hits = _CountingDict(limit._hits)
    _CountingDict.scans = 0
    with patch(_CLOCK, return_value=10.0):
        assert limit.acquire("new1").full
        assert _CountingDict.scans == 1
        # No window closes before 60: no scan for the next new keys
        for index in range(100):
            assert limit.acquire(f"new-{index}").full
        assert _CountingDict.scans == 1
        # A kept key is still counted without a scan
        assert limit.acquire("k1") == Decision(allowed=False, retry_after=50)
        assert _CountingDict.scans == 1
    with patch(_CLOCK, return_value=60.0):
        assert limit.acquire("new1").allowed
        assert _CountingDict.scans == 2


def test_evicting_table_scanned_once_until_a_window_closes():
    limit = RateLimit(limit=1, window=60, max_keys=100, evict=True)
    with patch(_CLOCK, return_value=0.0):
        for index in range(100):
            limit.acquire(f"k{index}")
    limit._hits = _CountingDict(limit._hits)
    _CountingDict.scans = 0
    with patch(_CLOCK, return_value=10.0):
        for index in range(50):
            assert limit.acquire(f"new-{index}").allowed
    assert _CountingDict.scans == 1


def test_next_scan_waits_for_the_earliest_window():
    limit = RateLimit(limit=5, window=60, max_keys=2)
    with patch(_CLOCK, return_value=0.0):
        limit.acquire("a")
    with patch(_CLOCK, return_value=30.0):
        limit.acquire("b")
        assert limit.acquire("c").full
    with patch(_CLOCK, return_value=59.0):
        assert limit.acquire("c").full
    with patch(_CLOCK, return_value=60.0):
        # a closed at 60, b is kept
        assert limit.acquire("c").allowed
        assert limit.acquire("d").full
