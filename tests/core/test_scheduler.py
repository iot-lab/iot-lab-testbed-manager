# SPDX-FileCopyrightText: 2026 Inria
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Tests for the periodic background-job scheduler."""

import asyncio
from datetime import datetime

import pytest

from app.core.scheduler import (
    _seconds_until,
    _seconds_until_weekday,
    daily_task,
    weekly_task,
)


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


class TestSecondsUntilWeekday:
    def test_later_this_week(self):
        # Wednesday 2026-11-18 01:00 -> Friday 05:00
        now = datetime(2026, 11, 18, 1, 0, 0)
        assert _seconds_until_weekday(4, 5, now) == (2 * 24 + 4) * 3600

    def test_later_today(self):
        now = datetime(2026, 11, 16, 1, 0, 0)  # Monday
        assert _seconds_until_weekday(0, 5, now) == 4 * 3600

    def test_passed_rolls_to_next_week(self):
        now = datetime(2026, 11, 16, 5, 0, 0)  # Monday 05:00
        assert _seconds_until_weekday(0, 5, now) == 7 * 24 * 3600


class TestWeeklyTask:
    @pytest.mark.anyio
    async def test_runs_and_survives_failures(self, monkeypatch):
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
        with pytest.raises(asyncio.CancelledError):
            await weekly_task(0, 5, job, "test")
        assert calls == 3


class TestUpdateUsageSummaryJob:
    @pytest.mark.anyio
    async def test_builds_the_summary_in_a_child_process(self, tmp_path, monkeypatch):
        """The node list is read in the API process, the summary is built in a
        spawned process from the statistics cache."""
        import json
        from unittest.mock import AsyncMock, MagicMock

        from app.core.scheduler import update_usage_summary_job
        from app.schemas.oar import Resource

        stats_dir = tmp_path / "statistics_new_api"
        stats_dir.mkdir()
        (stats_dir / "users.json").write_text("[]")
        (stats_dir / "experiments-offset.json").write_text("[0]")
        (stats_dir / "experiments-0.json").write_text(
            json.dumps(
                [
                    {
                        "id": 1,
                        "user": "alice",
                        "nb_nodes": 1,
                        "effective_duration": 60,
                        "nodes": ["m3-1.lille.iot-lab.info"],
                        "start_date": "2026-11-02T10:00:00Z",
                    }
                ]
            )
        )
        experiments = MagicMock()
        experiments.get_nodes = AsyncMock(
            return_value=[Resource(archi="m3:at86rf231", state="Alive")]
        )
        monkeypatch.setattr(
            "app.services.experiments_service.ExperimentsService",
            lambda _oar: experiments,
        )
        monkeypatch.setattr("app.clients.oar_client.OarClient", lambda _s: None)
        settings = MagicMock()
        settings.experiments_home_path = str(tmp_path)

        path = await update_usage_summary_job(settings)

        summary = json.loads(open(path).read())
        assert summary["fleet"] == {"all": 1, "m3": 1}
        assert summary["totals"][0]["nbexps"] == 1
