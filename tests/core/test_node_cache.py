# SPDX-FileCopyrightText: 2026 Inria
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Tests for the process-wide node-properties cache."""

import pytest

from app.core.node_cache import NodePropertiesCache


class TestNodePropertiesCache:
    @pytest.mark.anyio
    async def test_loads_once_and_serves_cached(self):
        calls = 0

        async def loader():
            nonlocal calls
            calls += 1
            return {1: {"network_address": "m3-1.grenoble"}}

        cache = NodePropertiesCache(ttl_seconds=600)
        first = await cache.get(loader)
        second = await cache.get(loader)
        assert first == second == {1: {"network_address": "m3-1.grenoble"}}
        assert calls == 1  # second read served from cache

    @pytest.mark.anyio
    async def test_reloads_when_stale(self):
        calls = 0

        async def loader():
            nonlocal calls
            calls += 1
            return {calls: {}}

        cache = NodePropertiesCache(ttl_seconds=0)  # always stale
        await cache.get(loader)
        await cache.get(loader)
        assert calls == 2

    @pytest.mark.anyio
    async def test_refresh_forces_reload(self):
        calls = 0

        async def loader():
            nonlocal calls
            calls += 1
            return {calls: {}}

        cache = NodePropertiesCache(ttl_seconds=600)
        await cache.get(loader)
        await cache.refresh(loader)
        assert calls == 2
        assert cache.is_fresh()

    @pytest.mark.anyio
    async def test_invalidate_triggers_reload(self):
        calls = 0

        async def loader():
            nonlocal calls
            calls += 1
            return {calls: {}}

        cache = NodePropertiesCache(ttl_seconds=600)
        await cache.get(loader)
        cache.invalidate()
        assert not cache.is_fresh()
        await cache.get(loader)
        assert calls == 2
