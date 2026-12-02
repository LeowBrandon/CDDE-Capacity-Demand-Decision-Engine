"""Demand Forecasting REST routes."""

from __future__ import annotations

import sqlite3

from fastapi import APIRouter, Depends

from cdde.db import db_dep
from cdde.forecasting.service import compute_forecast

router = APIRouter(prefix="/api/forecast", tags=["forecasting"])


@router.get("")
def get_forecast(
    plant: str = "Plant 02",
    product: str | None = None,
    conn: sqlite3.Connection = Depends(db_dep),
):
    return compute_forecast(conn, plant=plant, product=product)
