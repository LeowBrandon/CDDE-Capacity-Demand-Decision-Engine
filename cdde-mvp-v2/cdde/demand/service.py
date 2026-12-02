"""Business service layer for Integrated Demand Register."""

from __future__ import annotations

import csv
import io
import sqlite3
from datetime import datetime

from fastapi import HTTPException

from cdde.demand.repository import (
    find_semantic_duplicates,
    get_demand_by_id,
    insert_demand_record,
    query_demands,
)
from cdde.schemas import DemandIn


def validate_plant_and_product(conn: sqlite3.Connection, plant: str, product: str) -> None:
    if not conn.execute("SELECT 1 FROM plants WHERE name=?", (plant,)).fetchone():
        raise HTTPException(400, f"Unknown plant '{plant}'")
    if not conn.execute("SELECT 1 FROM products WHERE name=?", (product,)).fetchone():
        raise HTTPException(400, f"Unknown product '{product}'")


def create_demand(conn: sqlite3.Connection, d: DemandIn) -> dict:
    validate_plant_and_product(conn, d.plant, d.product)
    if d.demand_id and conn.execute("SELECT 1 FROM demands WHERE demand_id=?", (d.demand_id,)).fetchone():
        raise HTTPException(409, f"Demand ID '{d.demand_id}' already exists")
    dups = find_semantic_duplicates(
        conn, d.plant, d.product, d.project_name or d.customer_name, d.required_date, d.quantity, d.source_reference
    )
    did = insert_demand_record(conn, d)
    conn.commit()
    rec = get_demand_by_id(conn, did)
    return {"demand_id": did, "demand": rec, "duplicate_warnings": dups}


def update_demand(conn: sqlite3.Connection, demand_id: str, d: DemandIn) -> dict:
    existing = conn.execute("SELECT * FROM demands WHERE demand_id=?", (demand_id,)).fetchone()
    if existing is None:
        raise HTTPException(404, f"Demand '{demand_id}' not found")
    validate_plant_and_product(conn, d.plant, d.product)
    now = datetime.now().isoformat()
    conn.execute(
        """UPDATE demands SET
            demand_type=?, customer_name=?, project_name=?, plant=?, product=?,
            quantity=?, min_commitment=?, min_batch_size=?, required_date=?, latest_date=?,
            margin_per_unit=?, production_cost=?, operational_penalty=?,
            programme_days=?, programme_cost_per_day=?, programme_mode=?,
            critical_fulfilment_pct=?, contractual_priority=?, urgency_score=?,
            confidence=?, status=?, source_type=?, source_reference=?, updated_at=?
           WHERE demand_id=?""",
        (
            d.demand_type, d.customer_name, d.project_name, d.plant, d.product,
            d.quantity, d.min_commitment, d.min_batch_size, d.required_date, d.latest_date,
            d.margin_per_unit, d.production_cost, d.operational_penalty,
            d.programme_days, d.programme_cost_per_day, d.programme_mode,
            d.critical_fulfilment_pct, d.contractual_priority, d.urgency_score,
            d.confidence, d.status, d.source_type, d.source_reference, now, demand_id,
        ),
    )
    conn.commit()
    return {"ok": True, "demand": get_demand_by_id(conn, demand_id)}


def delete_demand(conn: sqlite3.Connection, demand_id: str) -> dict:
    cur = conn.execute("DELETE FROM demands WHERE demand_id=?", (demand_id,))
    if cur.rowcount == 0:
        raise HTTPException(404, f"Demand '{demand_id}' not found")
    conn.commit()
    return {"ok": True, "deleted": demand_id}


def export_demands_csv(conn: sqlite3.Connection, plant: str | None = None, product: str | None = None) -> str:
    rows = query_demands(conn, plant=plant, product=product, limit=5000)
    buf = io.StringIO()
    fields = [
        "demand_id", "demand_type", "customer_name", "project_name", "plant", "product",
        "quantity", "allocated", "remaining_quantity", "required_date", "latest_date",
        "margin_per_unit", "programme_days", "programme_cost_per_day", "programme_exposure",
        "programme_mode", "confidence", "status", "source_type",
    ]
    writer = csv.DictWriter(buf, fieldnames=fields, extrasaction="ignore")
    writer.writeheader()
    for r in rows:
        writer.writerow(r)
    return buf.getvalue()
