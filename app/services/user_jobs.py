# SPDX-FileCopyrightText: 2026 Inria
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Deletion of the OAR jobs of a user leaving the testbed (deactivation,
deletion, inactive owner at the start of a job)."""

import logging

from app.clients.oar_client import OarClient

logger = logging.getLogger(__name__)

# The jobs holding or about to hold nodes
PENDING_STATES = "Waiting,Hold,toLaunch,Launching,Running,Suspended,Resuming"


async def delete_job(oar: OarClient, job_id: int, login: str, reason: str) -> bool:
    """Delete a job of `login` through the OAR API, as `iotlab-experiment
    stop` does. A failure is logged, never raised.

    The identity is the owner's, which OAR always allows to delete its
    jobs: the OAR client has no admin credentials (the OAR API trusts the
    X_REMOTE_IDENT header, API_TRUST_IDENT), so an owner OAR cannot
    resolve (deleted from LDAP) leaves the job to an admin (oardel).
    """
    try:
        await oar.stop_job(job_id, login)
    except Exception as exc:  # noqa: BLE001 - best effort, logged
        cause = exc.__cause__ or exc
        logger.error(
            "Job %d of %s NOT deleted as %s (%s): %s; delete it by hand",
            job_id,
            login,
            login,
            reason,
            cause,
        )
        return False
    logger.info("Job %d of %s deleted as %s (%s)", job_id, login, login, reason)
    return True


async def delete_user_jobs(oar: OarClient, login: str, reason: str) -> int:
    """Delete the waiting and running jobs of a user; the number deleted.

    Best effort: a job not listed or not deleted is logged as an error (an
    admin deletes it by hand), the caller goes on.
    """
    try:
        jobs = await oar.get_jobs_details(
            PENDING_STATES, "0", "0", include_nodes=False, user_login=login
        )
    except Exception as exc:  # noqa: BLE001 - best effort, logged
        logger.error("Jobs of %s NOT listed, none deleted (%s): %s", login, reason, exc)
        return 0
    deleted = 0
    for job in jobs:
        if job.id is None or (job.user and job.user != login):
            continue
        if await delete_job(oar, job.id, login, reason):
            deleted += 1
    if jobs:
        logger.info(
            "%d of %d job(s) of %s deleted (%s)", deleted, len(jobs), login, reason
        )
    return deleted
