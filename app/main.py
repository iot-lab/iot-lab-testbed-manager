from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.core.config import get_settings
from app.routers import (
    drawgantt,
    experiments,
    firmwares,
    groups,
    monitoring,
    nodes,
    oar,
    sites,
    statistics,
    user,
    users,
)

settings = get_settings()

app = FastAPI(
    title="IoT-LAB Testbed Manager",
    version="2.0.0",
    root_path=settings.api_prefix,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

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
app.include_router(oar.router)


@app.get("/health")
def health() -> dict:
    return {"status": "ok"}
