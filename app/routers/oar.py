# SPDX-FileCopyrightText: 2026 Inria
# SPDX-License-Identifier: AGPL-3.0-or-later

"""OAR router — prologue/epilogue callbacks from OAR scheduler (path prefix /oar)."""

import asyncio
import logging

from fastapi import APIRouter, Body, Depends, HTTPException, status

from app.core.deps import get_experiment_service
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
    body: dict = Body(...),
    admin_user: User = Depends(get_admin_user),
    service: ExperimentService = Depends(get_experiment_service),
):
    exp_id = _job_id(body)
    try:
        async with asyncio.timeout(SCRIPT_DEADLINE):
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
