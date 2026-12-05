# SPDX-FileCopyrightText: 2026 Inria
# SPDX-License-Identifier: AGPL-3.0-or-later

import asyncio
import contextlib
import logging
from collections.abc import AsyncIterator

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.clients.oar_client import OarClient
from app.clients.postgres_client import close_pools
from app.clients.rest_client import close_clients
from app.core.access_log import AccessLogMiddleware
from app.core.config import get_settings
from app.core.errors import install_error_handlers
from app.core.logging import configure_logging
from app.core.node_cache import get_node_cache, refresh_loop
from app.core.scheduler import (
    daily_task,
    purge_activation_files_job,
    update_statistics_job,
    update_usage_summary_job,
    weekly_task,
)
from app.core.session import SessionRenewalMiddleware
from app.core.tokens import check_key
from app.core.trailing_slash import StripTrailingSlashMiddleware
from app.routers import (
    auth,
    drawgantt,
    experiments,
    firmwares,
    groups,
    monitoring,
    nodes,
    oar,
    radio,
    sites,
    statistics,
    user,
    users,
)

settings = get_settings()
configure_logging(settings.log_level)
logger = logging.getLogger(__name__)


@contextlib.asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    """Warm and periodically refresh the node-properties cache."""
    check_key(settings)  # logs an error when the key is set but unusable
    oar_client = OarClient(settings)
    cache = get_node_cache()
    loader = oar_client._fetch_resources_properties

    # Warm the cache at startup; don't block startup if OAR is unreachable.
    try:
        await cache.refresh(loader)
    except Exception:  # noqa: BLE001 - the refresh loop retries
        logger.warning("Node properties cache warm-up failed", exc_info=True)

    tasks = [
        asyncio.create_task(
            refresh_loop(cache, loader, settings.node_cache_ttl_seconds)
        )
    ]
    if settings.statistics_hour >= 0:
        tasks.append(
            asyncio.create_task(
                daily_task(
                    settings.statistics_hour,
                    lambda: update_statistics_job(settings),
                    "statistics",
                )
            )
        )
        if settings.statistics_summary_weekday >= 0:
            tasks.append(
                asyncio.create_task(
                    weekly_task(
                        settings.statistics_summary_weekday,
                        settings.statistics_summary_hour,
                        lambda: update_usage_summary_job(settings),
                        "usage-summary",
                    )
                )
            )
        tasks.append(
            asyncio.create_task(
                daily_task(
                    settings.activation_cleanup_hour,
                    lambda: purge_activation_files_job(settings),
                    "activation-cleanup",
                )
            )
        )
    try:
        yield
    finally:
        for task in tasks:
            task.cancel()
        for task in tasks:
            with contextlib.suppress(asyncio.CancelledError):
                await task
        await close_pools()
        await close_clients()


app = FastAPI(
    title="IoT-LAB Testbed Manager",
    version="2.0.0",
    root_path=settings.api_prefix,
    lifespan=lifespan,
)

install_error_handlers(app)

app.add_middleware(StripTrailingSlashMiddleware)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    # Never the cookie nor the browser's credentials across origins: any
    # origin is allowed, a script of another site must not act as the user
    allow_credentials=False,
    allow_methods=["*"],
    allow_headers=["*"],
)

# Sets the cookie of a renewed portal session on any response
app.add_middleware(SessionRenewalMiddleware)

# Outermost, so that the duration covers the whole request handling
app.add_middleware(AccessLogMiddleware)

app.include_router(experiments.router)
app.include_router(nodes.router)
app.include_router(firmwares.router)
app.include_router(monitoring.router)
app.include_router(users.router)
app.include_router(user.router)
app.include_router(groups.router)
app.include_router(drawgantt.router)
app.include_router(statistics.router)
app.include_router(sites.router)
app.include_router(radio.router)
app.include_router(oar.router)
app.include_router(auth.router)
app.include_router(auth.tokens_router)


@app.get("/health")
def health() -> dict:
    return {"status": "ok"}
