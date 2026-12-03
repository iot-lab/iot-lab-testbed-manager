# SPDX-FileCopyrightText: 2026 Inria
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Drawgantt router — Gantt chart data (path prefix /drawgantt)."""

import logging
from datetime import datetime

from fastapi import APIRouter, Depends, HTTPException, status

from app.core.deps import get_experiments_service
from app.services.experiments_service import ExperimentsService

router = APIRouter(prefix="/drawgantt", tags=["drawgantt"])
logger = logging.getLogger(__name__)


def _parse_dt(value: str) -> datetime:
    try:
        return datetime.fromisoformat(value)
    except ValueError:
        return datetime.fromtimestamp(float(value))


@router.get("/experiments")
async def get_drawgantt_experiments(
    start: str,
    stop: str,
    service: ExperimentsService = Depends(get_experiments_service),
):
    try:
        jobs = await service.get_experiments_drawgantt(
            _parse_dt(start), _parse_dt(stop)
        )
        return {"items": [j.model_dump(exclude_none=True) for j in jobs]}
    except Exception as exc:
        raise HTTPException(status.HTTP_500_INTERNAL_SERVER_ERROR, detail=str(exc))


@router.get("/nodes")
async def get_drawgantt_nodes(
    start: str,
    stop: str,
    service: ExperimentsService = Depends(get_experiments_service),
):
    try:
        states = await service.get_nodes_drawgantt(_parse_dt(start), _parse_dt(stop))
        return {"items": [s.model_dump(exclude_none=True) for s in states]}
    except Exception as exc:
        raise HTTPException(status.HTTP_500_INTERNAL_SERVER_ERROR, detail=str(exc))
