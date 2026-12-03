# SPDX-FileCopyrightText: 2026 Inria
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Tests for PostgresClient helpers."""

from contextlib import asynccontextmanager
from unittest.mock import AsyncMock, patch

import pytest

from app.clients.postgres_client import PostgresClient, _to_pg_params


class TestPostgresHelpers:
    def test_to_pg_params_no_placeholders(self):
        assert _to_pg_params("SELECT 1") == "SELECT 1"

    def test_to_pg_params_single(self):
        assert (
            _to_pg_params("SELECT * FROM t WHERE id = ?")
            == "SELECT * FROM t WHERE id = $1"
        )

    def test_to_pg_params_multiple(self):
        result = _to_pg_params("? AND ? AND ?")
        assert result == "$1 AND $2 AND $3"


def _pool_returning(conn) -> object:
    """Build a fake pool whose acquire() yields `conn` as an async context."""

    class _FakePool:
        @asynccontextmanager
        async def acquire(self):
            yield conn

    return _FakePool()


class TestPostgresClient:
    def _make_conn(self, fetch_result=None, fetchval_result=None):
        conn = AsyncMock()
        conn.fetch.return_value = fetch_result or []
        conn.fetchval.return_value = fetchval_result
        return conn

    @pytest.mark.anyio
    async def test_fetch_returns_rows(self):
        fake_conn = self._make_conn(fetch_result=[{"id": 1}])
        with patch(
            "app.clients.postgres_client._get_pool",
            AsyncMock(return_value=_pool_returning(fake_conn)),
        ):
            client = PostgresClient("host", "db", "user", "pass")
            rows = await client.fetch("SELECT * FROM t WHERE id = ?", 1)
        assert rows == [{"id": 1}]
        fake_conn.fetch.assert_awaited_once_with("SELECT * FROM t WHERE id = $1", 1)

    @pytest.mark.anyio
    async def test_fetch_propagates_exception(self):
        fake_conn = self._make_conn()
        fake_conn.fetch.side_effect = RuntimeError("db error")
        with patch(
            "app.clients.postgres_client._get_pool",
            AsyncMock(return_value=_pool_returning(fake_conn)),
        ):
            client = PostgresClient("host", "db", "user", "pass")
            with pytest.raises(RuntimeError):
                await client.fetch("SELECT 1")

    @pytest.mark.anyio
    async def test_fetchval_returns_value(self):
        fake_conn = self._make_conn(fetchval_result=42.0)
        with patch(
            "app.clients.postgres_client._get_pool",
            AsyncMock(return_value=_pool_returning(fake_conn)),
        ):
            client = PostgresClient("host", "db", "user", "pass")
            val = await client.fetchval("SELECT ? + ?", 20, 22)
        assert val == 42.0
        fake_conn.fetchval.assert_awaited_once_with("SELECT $1 + $2", 20, 22)

    @pytest.mark.anyio
    async def test_fetchval_propagates_exception(self):
        fake_conn = self._make_conn()
        fake_conn.fetchval.side_effect = RuntimeError("db error")
        with patch(
            "app.clients.postgres_client._get_pool",
            AsyncMock(return_value=_pool_returning(fake_conn)),
        ):
            client = PostgresClient("host", "db", "user", "pass")
            with pytest.raises(RuntimeError):
                await client.fetchval("SELECT 1")


class TestConnectionParams:
    @pytest.mark.anyio
    async def test_password_with_reserved_characters_passed_verbatim(self, monkeypatch):
        """No DSN: a password like "p@ss/w:rd#1" must reach asyncpg unchanged."""
        from unittest.mock import AsyncMock

        from app.clients import postgres_client

        captured = {}

        async def fake_create_pool(**kwargs):
            captured.update(kwargs)
            return AsyncMock()

        monkeypatch.setattr(postgres_client.asyncpg, "create_pool", fake_create_pool)
        postgres_client._pools.clear()
        client = postgres_client.PostgresClient(
            "oar-postgres", "oar", "oar_ro", "p@ss/w:rd#1"
        )
        await postgres_client._get_pool(client._params)
        assert captured["host"] == "oar-postgres"
        assert captured["database"] == "oar"
        assert captured["user"] == "oar_ro"
        assert captured["password"] == "p@ss/w:rd#1"
        postgres_client._pools.clear()
