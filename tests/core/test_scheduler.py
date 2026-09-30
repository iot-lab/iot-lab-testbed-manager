"""Tests for the periodic background-job scheduler."""

import asyncio
from datetime import datetime

import pytest

from app.core.scheduler import _seconds_until, daily_task


class TestSecondsUntil:
    def test_later_today(self):
        now = datetime(2026, 6, 12, 1, 0, 0)
        assert _seconds_until(4, now) == 3 * 3600

    def test_rolls_to_tomorrow_when_passed(self):
        now = datetime(2026, 6, 12, 5, 0, 0)
        # 04:00 already passed today -> next is 04:00 tomorrow (23h away).
        assert _seconds_until(4, now) == 23 * 3600

    def test_exactly_now_rolls_to_tomorrow(self):
        now = datetime(2026, 6, 12, 4, 0, 0)
        assert _seconds_until(4, now) == 24 * 3600


class TestDailyTask:
    @pytest.mark.anyio
    async def test_runs_job_each_cycle(self, monkeypatch):
        calls = 0

        async def fake_sleep(_seconds):
            return None

        async def job():
            nonlocal calls
            calls += 1
            if calls >= 2:
                # Stop the loop after the job has run a couple of times.
                raise asyncio.CancelledError

        monkeypatch.setattr("app.core.scheduler.asyncio.sleep", fake_sleep)
        with pytest.raises(asyncio.CancelledError):
            await daily_task(4, job, "test")
        assert calls == 2

    @pytest.mark.anyio
    async def test_job_failure_does_not_kill_loop(self, monkeypatch):
        calls = 0

        async def fake_sleep(_seconds):
            return None

        async def job():
            nonlocal calls
            calls += 1
            if calls >= 3:
                raise asyncio.CancelledError
            raise RuntimeError("boom")

        monkeypatch.setattr("app.core.scheduler.asyncio.sleep", fake_sleep)
        # The loop swallows RuntimeError and keeps going; CancelledError stops it.
        with pytest.raises(asyncio.CancelledError):
            await daily_task(4, job, "test")
        assert calls == 3


class TestDailyTaskLogging:
    @pytest.mark.anyio
    async def test_success_and_failure_are_logged(self, monkeypatch, caplog):
        import logging

        calls = 0

        async def fake_sleep(_seconds):
            return None

        async def job():
            nonlocal calls
            calls += 1
            if calls == 2:
                raise RuntimeError("boom")
            if calls >= 3:
                raise asyncio.CancelledError

        monkeypatch.setattr("app.core.scheduler.asyncio.sleep", fake_sleep)
        with caplog.at_level(logging.INFO, logger="app.core.scheduler"):
            with pytest.raises(asyncio.CancelledError):
                await daily_task(4, job, "stats")
        assert "Scheduled task stats done in" in caplog.text
        failed = [r for r in caplog.records if "failed after" in r.getMessage()]
        assert failed[0].levelno == logging.ERROR
        assert failed[0].exc_info is not None
