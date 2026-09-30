"""Periodic background jobs (statistics regeneration, activation cleanup).

The original Java service ran these nightly via java.util.Timer: statistics at
04:00 and stale activation-file cleanup at 03:00. We replicate a daily cadence
here with asyncio tasks started from the FastAPI lifespan.
"""

import asyncio
import logging
import time
from datetime import datetime, timedelta

logger = logging.getLogger(__name__)


def _seconds_until(hour: int, now: datetime | None = None) -> float:
    """Seconds from `now` until the next occurrence of `hour`:00 local time."""
    now = now or datetime.now()
    target = now.replace(hour=hour, minute=0, second=0, microsecond=0)
    if target <= now:
        target += timedelta(days=1)
    return (target - now).total_seconds()


async def daily_task(hour: int, job, name: str) -> None:
    """Run `job` once per day at `hour`:00, logging and surviving failures."""
    while True:
        await asyncio.sleep(_seconds_until(hour))
        started = time.monotonic()
        try:
            logger.info("Running scheduled task: %s", name)
            await job()
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 - keep the daily loop alive on failure
            logger.error(
                "Scheduled task %s failed after %.1fs",
                name,
                time.monotonic() - started,
                exc_info=True,
            )
        else:
            logger.info(
                "Scheduled task %s done in %.1fs", name, time.monotonic() - started
            )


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
