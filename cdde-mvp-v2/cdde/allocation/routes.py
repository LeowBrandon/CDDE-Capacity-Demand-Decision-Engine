"""Allocation Workbench & Governance REST routes."""

from __future__ import annotations

import sqlite3

from fastapi import APIRouter, Depends

from cdde.allocation.service import (
    approve_recommendation,
    compute_bucket_allocation,
    get_latest_recommendation,
    override_allocation,
    persist_allocation_run,
    resolve_rule6_review,
)
from cdde.auth.security import require_permission
from cdde.db import db_dep
from cdde.schemas import ApproveAllocationIn, OverrideIn, ReviewResolutionIn

router = APIRouter(prefix="/api/allocation", tags=["allocation"])


@router.post("/run")
def run_allocation(
    plant: str = "Plant 02",
    product: str | None = None,
    production_date: str | None = None,
    programme_mode: str = "auto",
    enforce_forecast_cap: bool = True,
    enforce_min_batch: bool = True,
    enforce_min_commitment: bool = True,
    conn: sqlite3.Connection = Depends(db_dep),
    user: dict = Depends(require_permission("allocation:run")),
):
    result = compute_bucket_allocation(
        conn,
        plant=plant,
        product=product,
        production_date=production_date,
        programme_mode=programme_mode,
        enforce_forecast_cap=enforce_forecast_cap,
        enforce_min_batch=enforce_min_batch,
        enforce_min_commitment=enforce_min_commitment,
    )
    persist_allocation_run(conn, result, user=user["username"])
    return result


@router.get("/compare-modes")
def compare_programme_modes(
    plant: str = "Plant 02",
    product: str | None = None,
    production_date: str | None = None,
    conn: sqlite3.Connection = Depends(db_dep),
):
    """Compare Proportional vs Critical-Path Threshold MILP protection side-by-side."""
    prop = compute_bucket_allocation(
        conn, plant=plant, product=product, production_date=production_date, programme_mode="proportional"
    )
    thresh = compute_bucket_allocation(
        conn, plant=plant, product=product, production_date=production_date, programme_mode="threshold"
    )
    return {
        "plant": prop["plant"],
        "product": prop["product"],
        "production_date": prop["production_date"],
        "proportional": prop,
        "threshold": thresh,
        "value_difference": round(thresh["total_value"] - prop["total_value"], 2),
    }


@router.get("/recommendation")
def recommendation(
    plant: str = "Plant 02",
    product: str | None = None,
    production_date: str | None = None,
    conn: sqlite3.Connection = Depends(db_dep),
):
    return get_latest_recommendation(conn, plant=plant, product=product, production_date=production_date)


@router.post("/approve")
def approve(
    plant: str = "Plant 02",
    product: str | None = None,
    production_date: str | None = None,
    user_name: str | None = None,
    body: ApproveAllocationIn | None = None,
    conn: sqlite3.Connection = Depends(db_dep),
    actor: dict = Depends(require_permission("allocation:decide")),
):
    req = body or ApproveAllocationIn(
        plant=plant,
        product=product,
        production_date=production_date,
        user=user_name or actor["username"],
    )
    return approve_recommendation(conn, req, actor=actor)


@router.post("/override")
def override(
    body: OverrideIn,
    plant: str | None = None,
    conn: sqlite3.Connection = Depends(db_dep),
    actor: dict = Depends(require_permission("allocation:decide")),
):
    if plant:
        body.plant = plant
    return override_allocation(conn, body, actor=actor)


@router.post("/review/{audit_id}")
def resolve_review(
    audit_id: int,
    body: ReviewResolutionIn,
    conn: sqlite3.Connection = Depends(db_dep),
    actor: dict = Depends(require_permission("allocation:review")),
):
    return resolve_rule6_review(conn, audit_id, body, actor=actor)
