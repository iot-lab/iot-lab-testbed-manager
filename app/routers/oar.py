# SPDX-FileCopyrightText: 2026 Inria
# SPDX-License-Identifier: AGPL-3.0-or-later

"""OAR router — prologue/epilogue callbacks from OAR scheduler (path prefix /oar)."""

import asyncio
import logging
from enum import Enum

from fastapi import APIRouter, BackgroundTasks, Body, Depends, HTTPException, status

from app.clients.ldap_client import (
    LDAP_UNAVAILABLE_ERRORS,
    LdapClient,
    LdapException,
    LdapUnavailableError,
)
from app.core.deps import get_experiment_service, get_ldap_client
from app.core.security import get_admin_user
from app.schemas.user import User
from app.services.experiment_service import ExperimentService

router = APIRouter(prefix="/oar", tags=["oar"])
logger = logging.getLogger(__name__)

# OAR kills the server prologue/epilogue script after 480 s
# (SERVER_PROLOGUE_EPILOGUE_TIMEOUT) and then stops all its scheduling
# queues; the script gives up on its request after 450 s. Answering an
# error before that keeps the queues active: the script logs it and exits 0.
SCRIPT_DEADLINE = 420  # seconds

# The job of an inactive owner is deleted this long after the prologue
# answered: OAR has then ended the prologue and set the job Running, and
# the deletion is the one of a user stopping a running experiment.
# oardel only records the request (Leon kills the job later), it never
# waits for the job, so even a deletion during the prologue would not
# block it; after it, the job is in the state OAR kills at once.
INACTIVE_OWNER_DELETE_DELAY = 10.0  # seconds


class _Owner(Enum):
    ACTIVE = "active"
    INACTIVE = "inactive"
    MISSING = "missing"
    UNKNOWN = "unknown"


def _owner_state(ldap_client: LdapClient, login: str) -> _Owner:
    """State of the owner's account, read in LDAP (no cache, as the token
    check): UNKNOWN when LDAP cannot answer."""
    try:
        user = ldap_client.get_user(login)
    except (LdapUnavailableError, *LDAP_UNAVAILABLE_ERRORS) as exc:
        logger.warning("Owner %s not checked, LDAP unavailable: %s", login, exc)
        return _Owner.UNKNOWN
    except LdapException:
        return _Owner.MISSING
    except Exception as exc:  # noqa: BLE001 - never block the starts
        logger.warning("Owner %s not checked: %s", login, exc)
        return _Owner.UNKNOWN
    return _Owner.ACTIVE if user.is_active else _Owner.INACTIVE


async def _delete_later(
    service: ExperimentService, exp_id: int, owner: str, reason: str
) -> None:
    await asyncio.sleep(INACTIVE_OWNER_DELETE_DELAY)
    await service.delete_job(exp_id, owner, reason)


def _job_id(body: dict) -> int:
    """Extract the OAR job id. The scheduler sends `jobid`; older clients use `id`."""
    raw = body.get("jobid")
    if raw is None:
        raw = body.get("id")
    if raw is None:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, detail="Missing experiment id")
    return int(raw)


@router.post("/prologue")
async def oar_prologue(
    background: BackgroundTasks,
    body: dict = Body(...),
    admin_user: User = Depends(get_admin_user),
    service: ExperimentService = Depends(get_experiment_service),
    ldap_client: LdapClient = Depends(get_ldap_client),
):
    """Start the experiment on the sites. The job of an owner deactivated
    or deleted since its submission is not started but deleted (its nodes
    freed), with a 200: not an infrastructure failure for OAR. LDAP down:
    started, as before the check."""
    exp_id = _job_id(body)
    try:
        async with asyncio.timeout(SCRIPT_DEADLINE):
            owner = await service.get_owner(exp_id)
            state = await asyncio.to_thread(_owner_state, ldap_client, owner)
            if state in (_Owner.INACTIVE, _Owner.MISSING):
                logger.warning(
                    "Experiment %d of %s not started, account %s: job deleted",
                    exp_id,
                    owner,
                    state.value,
                )
                background.add_task(
                    _delete_later,
                    service,
                    exp_id,
                    owner,
                    f"owner {state.value} at the start",
                )
                return
            await service.start_experiment(exp_id)
    except Exception as exc:
        logger.exception("Prologue failed for experiment %s", exp_id)
        raise HTTPException(status.HTTP_500_INTERNAL_SERVER_ERROR, detail=str(exc))


@router.post("/epilogue")
async def oar_epilogue(
    body: dict = Body(...),
    admin_user: User = Depends(get_admin_user),
    service: ExperimentService = Depends(get_experiment_service),
):
    exp_id = _job_id(body)
    try:
        async with asyncio.timeout(SCRIPT_DEADLINE):
            await service.stop_experiment_sites(exp_id)
    except Exception as exc:
        logger.exception("Epilogue failed for experiment %s", exp_id)
        raise HTTPException(status.HTTP_500_INTERNAL_SERVER_ERROR, detail=str(exc))
