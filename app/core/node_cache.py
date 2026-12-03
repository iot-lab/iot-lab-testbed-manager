# SPDX-FileCopyrightText: 2026 Inria
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Process-wide cache of OAR node (resource) properties.

The testbed inventory (network address, archi, site, ... for every resource)
changes rarely but is needed on almost every request. The original Java service
kept it in an in-memory singleton refreshed at startup, on demand, and nightly.
This module provides the equivalent: a single cache shared by all OarClient
instances, refreshed on a TTL and invalidated when an admin updates the nodes.
"""

import asyncio
import logging
import time
from collections.abc import Awaitable, Callable

logger = logging.getLogger(__name__)

# Default time-to-live before the cached inventory is considered stale.
DEFAULT_TTL_SECONDS = 600

Loader = Callable[[], Awaitable[dict[int, dict[str, str]]]]


class NodePropertiesCache:
    """Caches resources-by-id, shared across requests, with a TTL.

    The cache is populated lazily by the first reader (or eagerly by the
    background refresh task) using a loader coroutine that performs the actual
    OAR REST call. Concurrent readers share a single in-flight load.
    """

    def __init__(self, ttl_seconds: int = DEFAULT_TTL_SECONDS) -> None:
        self._ttl = ttl_seconds
        self._data: dict[int, dict[str, str]] | None = None
        self._loaded_at: float = 0.0
        self._lock = asyncio.Lock()

    def is_fresh(self) -> bool:
        if self._data is None:
            return False
        return (time.monotonic() - self._loaded_at) < self._ttl

    async def get(self, loader: Loader) -> dict[int, dict[str, str]]:
        """Return cached resources, refreshing through `loader` if stale."""
        if self.is_fresh():
            assert self._data is not None
            return self._data
        async with self._lock:
            # Another coroutine may have refreshed while we waited for the lock.
            if self.is_fresh():
                assert self._data is not None
                return self._data
            self._data = await loader()
            self._loaded_at = time.monotonic()
            return self._data

    async def refresh(self, loader: Loader) -> None:
        """Force a reload regardless of TTL (e.g. after an admin node update)."""
        async with self._lock:
            self._data = await loader()
            self._loaded_at = time.monotonic()

    def invalidate(self) -> None:
        """Drop the cached data so the next reader reloads it."""
        self._data = None
        self._loaded_at = 0.0


# Single instance shared by every OarClient in the process.
_cache = NodePropertiesCache()


def get_node_cache() -> NodePropertiesCache:
    return _cache


async def refresh_loop(
    cache: NodePropertiesCache, loader: Loader, interval: int
) -> None:
    """Background task: refresh the cache every `interval` seconds."""
    while True:
        try:
            await cache.refresh(loader)
        except Exception:  # noqa: BLE001 - keep the loop alive on transient errors
            logger.warning("Node properties refresh failed", exc_info=True)
        await asyncio.sleep(interval)
