"""Capacity calendar routes."""

from __future__ import annotations

import sqlite3

from fastapi import APIRouter, Depends

from cdde.auth.security import require_permission
from cdde.capacity.service import create_capacity, list_capacities, update_capacity
from cdde.db import db_dep
from cdde.schemas import CapacityCreateIn, CapacityUpdateIn

router = APIRouter(prefix="/api/capacity", tags=["capacity"])


@router.get("")
def get_capacity(
    plant: str = "Plant 02",
    product: str | None = None,
    conn: sqlite3.Connection = Depends(db_dep),
):
    return list_capacities(conn, plant=plant, product=product)


@router.post("")
def post_capacity(
    body: CapacityCreateIn,
    conn: sqlite3.Connection = Depends(db_dep),
    _user: dict = Depends(require_permission("capacity:write")),
):
    return create_capacity(conn, body)


@router.put("/{plant}/{product}/{production_date}")
def put_capacity(
    plant: str,
    product: str,
    production_date: str,
    body: CapacityUpdateIn,
    conn: sqlite3.Connection = Depends(db_dep),
    _user: dict = Depends(require_permission("capacity:write")),
):
    return update_capacity(conn, plant, product, production_date, body)
