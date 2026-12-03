# SPDX-FileCopyrightText: 2026 Inria
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Sites router — site listing (path prefix /sites)."""

import logging

from fastapi import APIRouter, Depends, HTTPException, status

from app.core.deps import get_experiments_service
from app.services.experiments_service import ExperimentsService

router = APIRouter(prefix="/sites", tags=["sites"])
logger = logging.getLogger(__name__)


@router.get("/details")
async def get_sites_details(
    service: ExperimentsService = Depends(get_experiments_service),
):
    try:
        sites = await service.get_sites_details()
        return sites.model_dump(exclude_none=True)
    except Exception as exc:
        raise HTTPException(status.HTTP_500_INTERNAL_SERVER_ERROR, detail=str(exc))


@router.get("")
async def get_sites(
    service: ExperimentsService = Depends(get_experiments_service),
):
    try:
        sites = await service.get_sites()
        return sites.model_dump(exclude_none=True)
    except Exception as exc:
        raise HTTPException(status.HTTP_500_INTERNAL_SERVER_ERROR, detail=str(exc))
