# SPDX-FileCopyrightText: 2026 Inria
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Sites router: site listing and Yocto images (path prefix /sites)."""

import logging

from fastapi import APIRouter, Depends, HTTPException, status

from app.core.deps import get_experiments_service, get_site_images_service
from app.core.errors import error_detail
from app.core.security import require_scopes
from app.schemas.site_images import YoctoImages
from app.schemas.user import User
from app.services.experiment_service import SiteManagerError
from app.services.experiments_service import ExperimentsService
from app.services.site_images_service import SiteImagesService, UnknownSiteError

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


@router.get("/{site}/yocto")
async def get_site_yocto(
    site: str,
    current_user: User = Depends(require_scopes("read")),
    service: SiteImagesService = Depends(get_site_images_service),
) -> dict[str, YoctoImages]:
    """Yocto images offered on a site, per OAR archi (a8, rpi3): the distros
    the nodes can boot (image=yocto:<distro>) and their default one. The
    archis without Yocto image are absent; image=oci and
    image=oci:<reference> are checked at submission."""
    try:
        return await service.get_yocto(site)
    except UnknownSiteError as exc:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail=error_detail(exc))
    except SiteManagerError as exc:
        raise HTTPException(
            status.HTTP_503_SERVICE_UNAVAILABLE, detail=error_detail(exc)
        )
