"""Indexed SQL repository for the Integrated Demand Register."""

from __future__ import annotations

import sqlite3
import uuid
from datetime import date, datetime

from cdde.schemas import DemandIn


def enrich_demand(row: sqlite3.Row) -> dict:
    d = dict(row)
    prog_expo = float(d["programme_days"]) * float(d["programme_cost_per_day"])
    d["programme_exposure"] = round(prog_expo, 2)
    d["remaining_quantity"] = round(max(0.0, float(d["quantity"]) - float(d["allocated"])), 2)
    if d.get("latest_date") and d.get("required_date"):
        slack = (date.fromisoformat(d["latest_date"]) - date.fromisoformat(d["required_date"])).days
        d["slack_days"] = max(0, slack)
    else:
        d["slack_days"] = 0
    return d


def query_demands(
    conn: sqlite3.Connection,
    plant: str | None = None,
    product: str | None = None,
    demand_type: str | None = None,
    confidence: str | None = None,
    status: str | None = None,
    search: str | None = None,
    limit: int = 500,
    offset: int = 0,
) -> list[dict]:
    sql = "SELECT * FROM demands WHERE 1=1"
    args: list = []
    if plant:
        sql += " AND plant=?"
        args.append(plant)
    if product:
        sql += " AND product=?"
        args.append(product)
    if demand_type:
        sql += " AND demand_type=?"
        args.append(demand_type)
    if confidence:
        sql += " AND confidence=?"
        args.append(confidence)
    if status:
        sql += " AND status=?"
        args.append(status)
    if search:
        like = f"%{search.strip().lower()}%"
        sql += " AND (LOWER(customer_name) LIKE ? OR LOWER(project_name) LIKE ? OR LOWER(demand_id) LIKE ?)"
        args.extend([like, like, like])
    sql += " ORDER BY required_date, demand_id LIMIT ? OFFSET ?"
    args.extend([limit, offset])
    return [enrich_demand(r) for r in conn.execute(sql, args).fetchall()]


def get_demand_by_id(conn: sqlite3.Connection, demand_id: str) -> dict | None:
    row = conn.execute("SELECT * FROM demands WHERE demand_id=?", (demand_id,)).fetchone()
    return enrich_demand(row) if row else None


def find_semantic_duplicates(
    conn: sqlite3.Connection,
    plant: str,
    product: str,
    name: str,
    required_date: str,
    quantity: float,
    source_reference: str = "",
) -> list[dict]:
    """Detect both reference-ID duplicates and semantic near-duplicates."""
    matches = []
    if source_reference:
        row = conn.execute(
            "SELECT * FROM demands WHERE demand_id=? OR source_reference=?",
            (source_reference, source_reference),
        ).fetchone()
        if row:
            matches.append({"type": "exact_reference", "demand_id": row["demand_id"], "name": row["project_name"] or row["customer_name"]})
    norm_name = name.strip().lower()
    if norm_name:
        rows = conn.execute(
            """SELECT * FROM demands
               WHERE plant=? AND product=? AND required_date=? AND status!='Closed'
                 AND (LOWER(project_name)=? OR LOWER(customer_name)=?)""",
            (plant, product, required_date, norm_name, norm_name),
        ).fetchall()
        for r in rows:
            if abs(float(r["quantity"]) - quantity) <= max(1.0, 0.1 * quantity):
                if not any(m["demand_id"] == r["demand_id"] for m in matches):
                    matches.append(
                        {
                            "type": "semantic_duplicate",
                            "demand_id": r["demand_id"],
                            "name": r["project_name"] or r["customer_name"],
                            "quantity": float(r["quantity"]),
                            "required_date": r["required_date"],
                        }
                    )
    return matches


def generate_demand_id(demand_type: str) -> str:
    prefix = "INT" if demand_type == "Internal" else "EXT"
    return f"{prefix}-{uuid.uuid4().hex[:6].upper()}"


def insert_demand_record(
    conn: sqlite3.Connection,
    d: DemandIn,
    source_ref: str = "",
) -> str:
    did = (d.demand_id or "").strip() or generate_demand_id(d.demand_type)
    # If caller supplied an ID that collides, fall back to unique generated ID when called internally
    now = datetime.now().isoformat()
    conn.execute(
        """INSERT INTO demands(
            demand_id, demand_type, customer_name, project_name, plant, product,
            quantity, min_commitment, min_batch_size, required_date, latest_date,
            margin_per_unit, production_cost, operational_penalty,
            programme_days, programme_cost_per_day, programme_mode,
            critical_fulfilment_pct, contractual_priority, urgency_score,
            confidence, status, source_type, source_reference, created_at, updated_at
        ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
        (
            did, d.demand_type, d.customer_name, d.project_name, d.plant, d.product,
            d.quantity, d.min_commitment, d.min_batch_size, d.required_date, d.latest_date,
            d.margin_per_unit, d.production_cost, d.operational_penalty,
            d.programme_days, d.programme_cost_per_day, d.programme_mode,
            d.critical_fulfilment_pct, d.contractual_priority, d.urgency_score,
            d.confidence, d.status, d.source_type, source_ref or d.source_reference,
            now, now,
        ),
    )
    return did
