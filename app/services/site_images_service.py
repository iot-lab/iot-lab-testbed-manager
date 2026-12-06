# SPDX-FileCopyrightText: 2026 Inria
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Images the sites offer per OAR archi, read from their site manager
(GET /images) and kept a few minutes per site."""

import time
from collections.abc import Callable

import httpx
from pydantic import TypeAdapter

from app.clients.rest_client import RestClient
from app.core.config import Settings
from app.schemas.site_images import ArchiImages, YoctoImages, yocto_images
from app.services.experiment_service import SiteManagerError

# Seconds the offers of a site are kept
CACHE_TTL = 300.0
# A read answered at once by the site manager (no node command)
IMAGES_TIMEOUT = httpx.Timeout(15.0, connect=5.0)

_OFFERS = TypeAdapter(dict[str, ArchiImages])


class UnknownSiteError(LookupError):
    """No site manager is configured for the site"""

    def __init__(self, site: str) -> None:
        super().__init__(f"Unknown site {site!r}")


class SiteImagesService:
    """Offers of the sites, cached per site (successful reads only)"""

    def __init__(
        self,
        settings: Settings,
        ttl: float = CACHE_TTL,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._settings = settings
        self._ttl = ttl
        self._clock = clock
        self._cache: dict[str, tuple[float, dict[str, ArchiImages]]] = {}

    async def get(self, site: str) -> dict[str, ArchiImages]:
        """Offers of a site per OAR archi; UnknownSiteError without site
        manager, SiteManagerError when its site manager can't be read"""
        url = self._settings.site_manager_map.get(site, "")
        if not url:
            raise UnknownSiteError(site)
        cached = self._cache.get(site)
        now = self._clock()
        if cached is not None and now - cached[0] < self._ttl:
            return cached[1]
        try:
            raw = await RestClient(url, timeout=IMAGES_TIMEOUT).get("images")
            offers = _OFFERS.validate_json(raw)
        except Exception as exc:  # HTTP, JSON or validation error
            raise SiteManagerError(site, url, exc) from exc
        self._cache[site] = (now, offers)
        return offers

    async def get_yocto(self, site: str) -> dict[str, YoctoImages]:
        """Yocto images offered on a site per OAR archi"""
        return yocto_images(await self.get(site))
