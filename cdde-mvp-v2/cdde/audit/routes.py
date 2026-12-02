"""Audit Trail & Pilot Business Outcomes KPI REST routes."""

from __future__ import annotations

import sqlite3

from fastapi import APIRouter, Depends
from fastapi.responses import PlainTextResponse

from cdde.audit.service import (
    compute_kpi_dashboard,
    compute_override_analytics,
    export_audits_csv,
    list_audits,
    update_kpi,
)
from cdde.auth.security import require_permission
from cdde.db import db_dep
from cdde.schemas import KpiUpdateIn

router = APIRouter(tags=["audit-kpis"])


@router.get("/api/audit")
def get_audit(
    plant: str | None = None,
    action_type: str | None = None,
    review_only: bool = False,
    limit: int = 150,
    conn: sqlite3.Connection = Depends(db_dep),
):
    return list_audits(conn, plant=plant, action_type=action_type, review_only=review_only, limit=limit)


@router.get("/api/audit/analytics")
def get_audit_analytics(
    plant: str | None = None,
    conn: sqlite3.Connection = Depends(db_dep),
):
    return compute_override_analytics(conn, plant=plant)


@router.get("/api/audit/export.csv")
def get_audit_csv(
    plant: str | None = None,
    conn: sqlite3.Connection = Depends(db_dep),
):
    return PlainTextResponse(
        content=export_audits_csv(conn, plant=plant),
        media_type="text/csv",
        headers={"Content-Disposition": 'attachment; filename="cdde_decision_audit.csv"'},
    )


@router.get("/api/kpis")
def get_kpis(conn: sqlite3.Connection = Depends(db_dep)):
    return compute_kpi_dashboard(conn)


@router.put("/api/kpis/{kpi_id}")
def put_kpi(
    kpi_id: int,
    body: KpiUpdateIn,
    conn: sqlite3.Connection = Depends(db_dep),
    _user: dict = Depends(require_permission("kpi:write")),
):
    return update_kpi(conn, kpi_id, body)
