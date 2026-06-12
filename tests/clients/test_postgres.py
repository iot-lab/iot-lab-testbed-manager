"""Tests for PostgresClient helpers."""

from unittest.mock import AsyncMock, MagicMock, patch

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


class TestPostgresClient:
    def _make_conn(self, fetch_result=None, fetchval_result=None):
        conn = AsyncMock()
        conn.fetch.return_value = fetch_result or []
        conn.fetchval.return_value = fetchval_result
        conn.close = AsyncMock()
        return conn

    @pytest.mark.anyio
    async def test_fetch_returns_rows(self):
        fake_conn = self._make_conn(fetch_result=[{"id": 1}])
        with patch("app.clients.postgres_client.asyncpg.connect", return_value=fake_conn):
            client = PostgresClient("host", "db", "user", "pass")
            rows = await client.fetch("SELECT * FROM t WHERE id = ?", 1)
        assert rows == [{"id": 1}]
        fake_conn.fetch.assert_awaited_once_with("SELECT * FROM t WHERE id = $1", 1)
        fake_conn.close.assert_awaited_once()

    @pytest.mark.anyio
    async def test_fetch_closes_on_exception(self):
        fake_conn = self._make_conn()
        fake_conn.fetch.side_effect = RuntimeError("db error")
        with patch("app.clients.postgres_client.asyncpg.connect", return_value=fake_conn):
            client = PostgresClient("host", "db", "user", "pass")
            with pytest.raises(RuntimeError):
                await client.fetch("SELECT 1")
        fake_conn.close.assert_awaited_once()

    @pytest.mark.anyio
    async def test_fetchval_returns_value(self):
        fake_conn = self._make_conn(fetchval_result=42.0)
        with patch("app.clients.postgres_client.asyncpg.connect", return_value=fake_conn):
            client = PostgresClient("host", "db", "user", "pass")
            val = await client.fetchval("SELECT ? + ?", 20, 22)
        assert val == 42.0
        fake_conn.fetchval.assert_awaited_once_with("SELECT $1 + $2", 20, 22)
        fake_conn.close.assert_awaited_once()

    @pytest.mark.anyio
    async def test_fetchval_closes_on_exception(self):
        fake_conn = self._make_conn()
        fake_conn.fetchval.side_effect = RuntimeError("db error")
        with patch("app.clients.postgres_client.asyncpg.connect", return_value=fake_conn):
            client = PostgresClient("host", "db", "user", "pass")
            with pytest.raises(RuntimeError):
                await client.fetchval("SELECT 1")
        fake_conn.close.assert_awaited_once()
