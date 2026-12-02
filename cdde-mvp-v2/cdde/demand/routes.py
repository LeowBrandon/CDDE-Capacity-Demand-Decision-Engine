"""REST routes for the Integrated Demand Register."""

from __future__ import annotations

import sqlite3

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import PlainTextResponse

from cdde.auth.security import require_permission
from cdde.db import db_dep
from cdde.demand.repository import get_demand_by_id, query_demands
from cdde.demand.service import create_demand, delete_demand, export_demands_csv, update_demand
from cdde.schemas import DemandIn

router = APIRouter(prefix="/api/demands", tags=["demands"])


@router.get("")
def list_demands(
    plant: str | None = None,
    product: str | None = None,
    demand_type: str | None = None,
    confidence: str | None = None,
    status: str | None = None,
    search: str | None = None,
    limit: int = 500,
    offset: int = 0,
    conn: sqlite3.Connection = Depends(db_dep),
):
    return query_demands(
        conn,
        plant=plant,
        product=product,
        demand_type=demand_type,
        confidence=confidence,
        status=status,
        search=search,
        limit=limit,
        offset=offset,
    )


@router.get("/export.csv")
def export_csv(
    plant: str | None = None,
    product: str | None = None,
    conn: sqlite3.Connection = Depends(db_dep),
):
    csv_text = export_demands_csv(conn, plant=plant, product=product)
    return PlainTextResponse(
        content=csv_text,
        media_type="text/csv",
        headers={"Content-Disposition": 'attachment; filename="cdde_demand_register.csv"'},
    )


@router.get("/{demand_id}")
def get_demand(demand_id: str, conn: sqlite3.Connection = Depends(db_dep)):
    row = get_demand_by_id(conn, demand_id)
    if row is None:
        raise HTTPException(404, f"Demand '{demand_id}' not found")
    return row


@router.post("")
def post_demand(
    body: DemandIn,
    conn: sqlite3.Connection = Depends(db_dep),
    _user: dict = Depends(require_permission("demand:write")),
):
    return create_demand(conn, body)


@router.put("/{demand_id}")
def put_demand(
    demand_id: str,
    body: DemandIn,
    conn: sqlite3.Connection = Depends(db_dep),
    _user: dict = Depends(require_permission("demand:write")),
):
    return update_demand(conn, demand_id, body)


@router.delete("/{demand_id}")
def remove_demand(
    demand_id: str,
    conn: sqlite3.Connection = Depends(db_dep),
    _user: dict = Depends(require_permission("demand:write")),
):
    return delete_demand(conn, demand_id)
