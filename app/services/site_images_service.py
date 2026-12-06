# SPDX-FileCopyrightText: 2026 Inria
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Images the sites offer per OAR archi, read from their site manager
(GET /images) and kept a few minutes per site."""

import logging
import time
from collections.abc import Callable

import httpx
from pydantic import TypeAdapter

from app.clients.rest_client import RestClient
from app.core.config import Settings
from app.schemas.site_images import ArchiImages, YoctoImages, yocto_images

logger = logging.getLogger(__name__)

# Seconds the offers of a site are kept
CACHE_TTL = 300.0
# Seconds a site never read is answered unavailable after a failed read,
# without reading it again (submissions don't wait for it each time)
FAILURE_TTL = 30.0
# A read answered at once by the site manager (no node command)
IMAGES_TIMEOUT = httpx.Timeout(15.0, connect=5.0)

_OFFERS = TypeAdapter(dict[str, ArchiImages])


class UnknownSiteError(LookupError):
    """No site manager is configured for the site"""

    def __init__(self, site: str) -> None:
        super().__init__(f"Unknown site {site!r}")


class SiteImagesUnavailable(Exception):
    """The site manager of a site can't tell its offers and none was read
    before. The message names the site only (the cause is logged)."""

    def __init__(self, site: str) -> None:
        super().__init__(f"images of site {site} unavailable")
        self.site = site


class SiteImagesService:
    """Offers of the sites, cached per site; the last good read of a site
    is kept and served while its site manager can't be read"""

    def __init__(
        self,
        settings: Settings,
        ttl: float = CACHE_TTL,
        clock: Callable[[], float] = time.monotonic,
        failure_ttl: float = FAILURE_TTL,
    ) -> None:
        self._settings = settings
        self._ttl = ttl
        self._failure_ttl = failure_ttl
        self._clock = clock
        # site never read: time of its last failed read
        self._failures: dict[str, float] = {}
        # site: (time of the last read attempt, time of the last good read,
        # offers of that read)
        self._cache: dict[str, tuple[float, float, dict[str, ArchiImages]]] = {}

    async def get(self, site: str) -> dict[str, ArchiImages]:
        """Offers of a site per OAR archi; UnknownSiteError without site
        manager. When its site manager can't be read: the last good read
        (stale, logged), else SiteImagesUnavailable, also raised without a
        read for FAILURE_TTL seconds after the failure."""
        url = self._settings.site_manager_map.get(site, "")
        if not url:
            raise UnknownSiteError(site)
        cached = self._cache.get(site)
        now = self._clock()
        if cached is not None and now - cached[0] < self._ttl:
            return cached[2]
        failed = self._failures.get(site)
        if cached is None and failed is not None and now - failed < self._failure_ttl:
            raise SiteImagesUnavailable(site)
        try:
            raw = await RestClient(url, timeout=IMAGES_TIMEOUT).get("images")
            offers = _OFFERS.validate_json(raw)
        except Exception as exc:  # HTTP, JSON or validation error
            cause = str(exc) or type(exc).__name__
            if cached is None:
                logger.error("Images of %s unavailable (%s): %s", site, url, cause)
                self._failures[site] = now
                raise SiteImagesUnavailable(site) from exc
            # served stale until the next refresh, a TTL later
            logger.warning(
                "Images of %s unreadable (%s): %s; offers of %.0f s ago kept",
                site,
                url,
                cause,
                now - cached[1],
            )
            self._cache[site] = (now, cached[1], cached[2])
            return cached[2]
        self._cache[site] = (now, now, offers)
        self._failures.pop(site, None)
        return offers

    async def get_yocto(self, site: str) -> dict[str, YoctoImages]:
        """Yocto images offered on a site per OAR archi"""
        return yocto_images(await self.get(site))
