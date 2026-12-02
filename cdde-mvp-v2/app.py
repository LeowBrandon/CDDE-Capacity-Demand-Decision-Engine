"""CDDE — Capacity & Demand Decision Engine (MVP v2.0) ASGI Entry Point.

Run locally:
    uvicorn app:app --reload
"""

from __future__ import annotations

import time
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from cdde import __version__
from cdde.ai.routes import router as ai_router
from cdde.allocation.routes import router as allocation_router
from cdde.audit.routes import router as audit_router
from cdde.auth.routes import router as auth_router
from cdde.capacity.routes import router as capacity_router
from cdde.dashboard.routes import router as dashboard_router
from cdde.demand.routes import router as demand_router
from cdde.exceptions.routes import router as exceptions_router
from cdde.forecasting.routes import router as forecasting_router
from cdde.ingestion.routes import router as ingestion_router
from cdde.scenario.routes import router as scenario_router
from cdde.seed import bootstrap_database

STATIC_DIR = Path(__file__).resolve().parent / "static"


@asynccontextmanager
async def lifespan(_app: FastAPI):
    bootstrap_database()
    yield


def create_app() -> FastAPI:
    application = FastAPI(
        title="CDDE — Capacity & Demand Decision Engine",
        description=(
            "Lightweight decision-support platform for building-materials plants: "
            "one demand pool, one capacity view, exact MILP economic optimisation, "
            "local human decision ownership, and measurable financial outcomes."
        ),
        version=__version__,
        lifespan=lifespan,
    )

    @application.middleware("http")
    async def add_timing_header(request: Request, call_next):
        t0 = time.perf_counter()
        response = await call_next(request)
        elapsed_ms = (time.perf_counter() - t0) * 1000.0
        response.headers["X-Process-Time-Ms"] = f"{elapsed_ms:.2f}"
        return response

    application.include_router(auth_router)
    application.include_router(dashboard_router)
    application.include_router(demand_router)
    application.include_router(capacity_router)
    application.include_router(allocation_router)
    application.include_router(scenario_router)
    application.include_router(forecasting_router)
    application.include_router(exceptions_router)
    application.include_router(ingestion_router)
    application.include_router(ai_router)
    application.include_router(audit_router)

    if STATIC_DIR.exists():
        application.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")

    @application.get("/", include_in_schema=False)
    def serve_index():
        return FileResponse(str(STATIC_DIR / "index.html"))

    return application


bootstrap_database()
app = create_app()
