"""OAR router — prologue/epilogue callbacks from OAR scheduler (path prefix /oar)."""

import logging

from fastapi import APIRouter, Body, Depends, HTTPException, status

from app.core.deps import get_experiment_service
from app.services.experiment_service import ExperimentService

router = APIRouter(prefix="/oar", tags=["oar"])
logger = logging.getLogger(__name__)


@router.post("/prologue")
async def oar_prologue(
    body: dict = Body(...),
    service: ExperimentService = Depends(get_experiment_service),
):
    exp_id = body.get("id")
    if not exp_id:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, detail="Missing experiment id")
    try:
        await service.start_experiment(int(exp_id))
    except Exception as exc:
        logger.exception("Prologue failed for experiment %s", exp_id)
        raise HTTPException(status.HTTP_500_INTERNAL_SERVER_ERROR, detail=str(exc))


@router.post("/epilogue")
async def oar_epilogue(
    body: dict = Body(...),
    service: ExperimentService = Depends(get_experiment_service),
):
    exp_id = body.get("id")
    if not exp_id:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, detail="Missing experiment id")
    try:
        await service.stop_experiment_sites(int(exp_id))
    except Exception as exc:
        logger.exception("Epilogue failed for experiment %s", exp_id)
        raise HTTPException(status.HTTP_500_INTERNAL_SERVER_ERROR, detail=str(exc))
