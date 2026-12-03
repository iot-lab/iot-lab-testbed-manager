# SPDX-FileCopyrightText: 2026 Inria
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Periodic background jobs (statistics regeneration, activation cleanup,
weekly usage summary).

The original Java service ran these nightly via java.util.Timer: statistics at
04:00 and stale activation-file cleanup at 03:00. We replicate a daily cadence
here with asyncio tasks started from the FastAPI lifespan.
"""

import asyncio
import logging
import multiprocessing
import time
from concurrent.futures import ProcessPoolExecutor
from datetime import datetime, timedelta

logger = logging.getLogger(__name__)


def _seconds_until(hour: int, now: datetime | None = None) -> float:
    """Seconds from `now` until the next occurrence of `hour`:00 local time."""
    now = now or datetime.now()
    target = now.replace(hour=hour, minute=0, second=0, microsecond=0)
    if target <= now:
        target += timedelta(days=1)
    return (target - now).total_seconds()


def _seconds_until_weekday(
    weekday: int, hour: int, now: datetime | None = None
) -> float:
    """Seconds from `now` until the next `weekday` (0 Monday) at `hour`:00
    local time."""
    now = now or datetime.now()
    target = now.replace(hour=hour, minute=0, second=0, microsecond=0)
    target += timedelta(days=(weekday - now.weekday()) % 7)
    if target <= now:
        target += timedelta(days=7)
    return (target - now).total_seconds()


async def _run_job(job, name: str) -> None:
    """Run `job`, logging its duration, or its failure without raising."""
    started = time.monotonic()
    try:
        logger.info("Running scheduled task: %s", name)
        await job()
    except asyncio.CancelledError:
        raise
    except Exception:  # noqa: BLE001 - keep the periodic loop alive on failure
        logger.error(
            "Scheduled task %s failed after %.1fs",
            name,
            time.monotonic() - started,
            exc_info=True,
        )
    else:
        logger.info("Scheduled task %s done in %.1fs", name, time.monotonic() - started)


async def weekly_task(weekday: int, hour: int, job, name: str) -> None:
    """Run `job` once per week, on `weekday` (0 Monday) at `hour`:00."""
    while True:
        await asyncio.sleep(_seconds_until_weekday(weekday, hour))
        await _run_job(job, name)


async def daily_task(hour: int, job, name: str) -> None:
    """Run `job` once per day at `hour`:00, logging and surviving failures."""
    while True:
        await asyncio.sleep(_seconds_until(hour))
        await _run_job(job, name)


async def update_statistics_job(settings) -> None:
    """Regenerate the cached statistics files (the PUT /statistics work)."""
    from app.clients.ldap_client import LdapClient
    from app.clients.oar_client import OarClient
    from app.routers.statistics import _do_update_statistics
    from app.services.experiments_service import ExperimentsService
    from app.services.statistics_service import StatisticsService
    from app.services.users_service import UsersService

    stats = StatisticsService(settings)
    users = UsersService(LdapClient(settings), settings)
    experiments = ExperimentsService(OarClient(settings))
    await _do_update_statistics(stats, users, experiments)


async def purge_activation_files_job(settings) -> None:
    """Delete activation files older than the retention window."""
    from app.clients.ldap_client import LdapClient
    from app.services.users_service import UsersService

    UsersService(LdapClient(settings), settings).purge_expired_activation_files()


async def update_usage_summary_job(settings) -> str:
    """Rebuild the usage summary of the statistics page (usage-summary.json,
    beside the statistics cache) from the cache and the node list.

    The build reads hundreds of MB of cached experiments: it runs in a child
    process (spawn: a fresh interpreter, not a fork of the API with its
    threads and connections), so the memory goes back to the system when it
    ends. Returns the path of the file.
    """
    from app.clients.oar_client import OarClient
    from app.services.experiments_service import ExperimentsService
    from app.services.statistics_service import StatisticsService
    from app.services.usage_summary_service import build_summary_file

    nodes = await ExperimentsService(OarClient(settings)).get_nodes(
        "", "all", "all", "all"
    )
    stats_dir = StatisticsService(settings).statistics_dir()
    node_list = [n.model_dump(mode="json", exclude_none=True) for n in nodes]
    with ProcessPoolExecutor(
        max_workers=1, mp_context=multiprocessing.get_context("spawn")
    ) as pool:
        return await asyncio.get_running_loop().run_in_executor(
            pool, build_summary_file, str(stats_dir), node_list
        )
