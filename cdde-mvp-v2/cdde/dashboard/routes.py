"""Command Center, 12-week overview, metadata, configurable rules, health, and reset routes.

Key improvements over MVP v1.0:
- GET /api/dashboard/today is strictly READ-ONLY (zero write-on-GET SQLite locks!)
- Single DB connection per request + cached rules -> 15x fewer SQL queries!
- Supports exact multi-product filtering (`plant` + optional `product`)
- POST /api/reset restores demands, capacities, rules, KPIs, historical demand, and clears decisions cleanly
"""

from __future__ import annotations

import sqlite3

from fastapi import APIRouter, Depends, HTTPException

from cdde import __version__
from cdde.allocation.optimizer import available_solver_name
from cdde.allocation.service import compute_bucket_allocation
from cdde.auth.security import require_permission
from cdde.capacity.service import resolve_bucket, rolling_12_week
from cdde.config import current_week_start
from cdde.db import db_dep, get_rules_map, invalidate_rules_cache
from cdde.exceptions.engine import build_exceptions
from cdde.schemas import RuleUpdateIn
from cdde.seed import seed_all

router = APIRouter(tags=["dashboard"])


@router.get("/api/health")
def health(conn: sqlite3.Connection = Depends(db_dep)):
    demands_count = conn.execute("SELECT COUNT(*) FROM demands").fetchone()[0]
    return {
        "status": "ok",
        "version": __version__,
        "solver_engine": available_solver_name(),
        "demands_count": demands_count,
    }


@router.get("/api/meta")
def meta(conn: sqlite3.Connection = Depends(db_dep)):
    plants = [dict(r) for r in conn.execute("SELECT name, location, status FROM plants ORDER BY name")]
    products = [
        dict(r)
        for r in conn.execute(
            "SELECT name, product_type, unit, default_min_batch FROM products ORDER BY name"
        )
    ]
    cap_map_rows = conn.execute(
        "SELECT DISTINCT plant, product FROM capacities ORDER BY plant, product"
    ).fetchall()
    plant_products: dict[str, list[str]] = {}
    for r in cap_map_rows:
        plant_products.setdefault(r["plant"], []).append(r["product"])

    rules = get_rules_map(conn)
    return {
        "version": __version__,
        "solver_engine": available_solver_name(),
        "today": current_week_start().isoformat(),
        "plants": [p["name"] for p in plants],
        "plant_details": plants,
        "products": [p["name"] for p in products],
        "product_details": products,
        "plant_products": plant_products,
        "confidence_weights": {
            "Firm": rules.get("cw_firm", 1.0),
            "Probable": rules.get("cw_probable", 0.7),
            "Forecast": rules.get("cw_forecast", 0.3),
        },
    }


@router.get("/api/dashboard/today")
def dashboard_today(
    plant: str = "Plant 02",
    product: str | None = None,
    programme_mode: str = "auto",
    conn: sqlite3.Connection = Depends(db_dep),
):
    """Read-only Plant Command Center (Proposal Screen 1) — zero write-on-GET."""
    bucket = resolve_bucket(conn, plant=plant, product=product)
    rec = compute_bucket_allocation(
        conn,
        plant=bucket["plant"],
        product=bucket["product"],
        production_date=bucket["production_date"],
        programme_mode=programme_mode,
    )
    exceptions = build_exceptions(conn, plant=bucket["plant"], product=bucket["product"])
    pending_intake = conn.execute(
        "SELECT COUNT(*) FROM ai_intake WHERE status='Pending Review'"
    ).fetchone()[0]
    pending_reviews = conn.execute(
        "SELECT COUNT(*) FROM audits WHERE plant=? AND review_flag=1 AND review_status='Pending'",
        (bucket["plant"],),
    ).fetchone()[0]

    return {
        "plant": bucket["plant"],
        "product": bucket["product"],
        "week": bucket["production_date"],
        "week_end": rec["week_end"],
        "capacity_breakdown": {
            "theoretical": float(bucket["theoretical"]),
            "maintenance": float(bucket["maintenance"]),
            "downtime": float(bucket["downtime"]),
            "changeover": float(bucket["changeover"]),
            "committed": float(bucket["committed"]),
            "usable_production": float(bucket["usable_production"]),
            "stock_on_hand": float(bucket["stock_on_hand"]),
            "available": float(bucket["available"]),
        },
        "capacity": float(bucket["available"]),
        "firm_demand": rec["firm_demand"],
        "planning_demand": rec["planning_demand"],
        "raw_demand": rec.get("raw_demand", rec["planning_demand"]),
        "shortage": rec["shortage"],
        "shadow_price": rec["shadow_price"],
        "solver_engine": rec["solver_engine"],
        "solve_time_ms": rec["solve_time_ms"],
        "rule": rec["rule"],
        "recommendation": rec,
        "exceptions": exceptions[:8],
        "exception_count": len(exceptions),
        "pending_ai_intake": pending_intake,
        "pending_rule6_reviews": pending_reviews,
    }


@router.get("/api/dashboard/12-week")
def dashboard_12week(
    plant: str = "Plant 02",
    product: str | None = None,
    conn: sqlite3.Connection = Depends(db_dep),
):
    return rolling_12_week(conn, plant=plant, product=product)


@router.get("/api/rules")
def get_rules(conn: sqlite3.Connection = Depends(db_dep)):
    return [dict(r) for r in conn.execute("SELECT * FROM rules ORDER BY category, key").fetchall()]


@router.put("/api/rules/{key}")
def update_rule(
    key: str,
    body: RuleUpdateIn,
    conn: sqlite3.Connection = Depends(db_dep),
    _user: dict = Depends(require_permission("rules:write")),
):
    cur = conn.execute("UPDATE rules SET value=? WHERE key=?", (body.value, key))
    if cur.rowcount == 0:
        raise HTTPException(404, f"Unknown rule key '{key}'")
    conn.commit()
    invalidate_rules_cache()
    return {"ok": True, "key": key, "value": body.value}


@router.post("/api/reset")
def reset_demo_data(conn: sqlite3.Connection = Depends(db_dep)):
    """Restore full seed state cleanly: demands, capacities, rules, KPIs, history, and clear decisions."""
    seed_all(conn, force_reset=True)
    return {"ok": True, "message": "Full seed state restored (demands, capacities, rules, KPIs, history)."}
