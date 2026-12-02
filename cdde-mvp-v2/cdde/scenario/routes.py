"""Scenario Simulator REST routes."""

from __future__ import annotations

import sqlite3

from fastapi import APIRouter, Depends

from cdde.auth.security import require_permission
from cdde.db import db_dep
from cdde.scenario.service import evaluate_scenario, generate_presets, list_scenario_history
from cdde.schemas import ScenarioIn

router = APIRouter(prefix="/api/scenario", tags=["scenario"])


@router.post("/run")
def run_scenario(
    body: ScenarioIn,
    conn: sqlite3.Connection = Depends(db_dep),
    user: dict = Depends(require_permission("scenario:run")),
):
    body.created_by = body.created_by or user["username"]
    return evaluate_scenario(conn, body, save=True)


@router.get("/presets")
def get_presets(
    plant: str = "Plant 02",
    product: str | None = None,
    production_date: str | None = None,
    programme_mode: str = "auto",
    conn: sqlite3.Connection = Depends(db_dep),
):
    return generate_presets(
        conn, plant=plant, product=product, production_date=production_date, programme_mode=programme_mode
    )


@router.get("/history")
def get_history(
    plant: str | None = None,
    limit: int = 25,
    conn: sqlite3.Connection = Depends(db_dep),
):
    return list_scenario_history(conn, plant=plant, limit=limit)
