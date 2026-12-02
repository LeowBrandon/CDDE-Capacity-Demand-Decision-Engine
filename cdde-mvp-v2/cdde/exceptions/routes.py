"""Exception Center REST routes."""

from __future__ import annotations

import sqlite3

from fastapi import APIRouter, Depends

from cdde.db import db_dep
from cdde.exceptions.engine import build_exceptions

router = APIRouter(prefix="/api/exceptions", tags=["exceptions"])


@router.get("")
def list_exceptions(
    plant: str = "Plant 02",
    product: str | None = None,
    level: str | None = None,
    conn: sqlite3.Connection = Depends(db_dep),
):
    items = build_exceptions(conn, plant=plant, product=product)
    if level:
        items = [e for e in items if e["level"].upper() == level.upper()]
    return items
