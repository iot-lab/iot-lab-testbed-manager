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


class PostgresClient:
    def __init__(self, host: str, dbname: str, user: str, password: str):
        self._dsn = f"postgresql://{user}:{password}@{host}/{dbname}"

    async def fetch(self, query: str, *args: Any) -> list[asyncpg.Record]:
        conn = await asyncpg.connect(self._dsn)
        try:
            return await conn.fetch(_to_pg_params(query), *args)
        finally:
            await conn.close()

    async def fetchval(self, query: str, *args: Any) -> Any:
        conn = await asyncpg.connect(self._dsn)
        try:
            return await conn.fetchval(_to_pg_params(query), *args)
        finally:
            await conn.close()
