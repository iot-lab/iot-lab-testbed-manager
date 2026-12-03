# SPDX-FileCopyrightText: 2026 Inria
# SPDX-License-Identifier: AGPL-3.0-or-later

import asyncio
from typing import Any

import asyncpg


def _to_pg_params(query: str) -> str:
    """Replace ? placeholders with $1, $2, ... for asyncpg."""
    count = 0
    result = []
    for ch in query:
        if ch == "?":
            count += 1
            result.append(f"${count}")
        else:
            result.append(ch)
    return "".join(result)


# Connection parameters of one database: (host, dbname, user, password).
ConnParams = tuple[str, str, str, str]

# One pool per database, shared across PostgresClient instances for the
# process lifetime. asyncpg pools are bound to the event loop they were created
# on, so we key by (params, loop) and re-create if the loop changes (e.g.
# between tests). Parameters are passed as keywords rather than a DSN so that
# passwords with URL-reserved characters (@ / : # ? %) are sent verbatim.
_pools: dict[tuple[ConnParams, int], asyncpg.Pool] = {}
_pool_lock = asyncio.Lock()


async def _get_pool(params: ConnParams) -> asyncpg.Pool:
    loop_id = id(asyncio.get_running_loop())
    key = (params, loop_id)
    pool = _pools.get(key)
    if pool is not None:
        return pool
    async with _pool_lock:
        pool = _pools.get(key)
        if pool is None:
            host, dbname, user, password = params
            pool = await asyncpg.create_pool(
                host=host,
                database=dbname,
                user=user,
                password=password,
                min_size=1,
                max_size=10,
            )
            _pools[key] = pool
        return pool


async def close_pools() -> None:
    """Close every open pool (called on application shutdown)."""
    pools = list(_pools.items())
    _pools.clear()
    for _key, pool in pools:
        await pool.close()


class PostgresClient:
    def __init__(self, host: str, dbname: str, user: str, password: str):
        self._params: ConnParams = (host, dbname, user, password)

    async def fetch(self, query: str, *args: Any) -> list[asyncpg.Record]:
        pool = await _get_pool(self._params)
        async with pool.acquire() as conn:
            return await conn.fetch(_to_pg_params(query), *args)

    async def fetchval(self, query: str, *args: Any) -> Any:
        pool = await _get_pool(self._params)
        async with pool.acquire() as conn:
            return await conn.fetchval(_to_pg_params(query), *args)
