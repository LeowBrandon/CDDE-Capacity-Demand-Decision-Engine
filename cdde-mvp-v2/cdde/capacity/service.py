"""Usable capacity calculation and single-query 12-week rolling aggregation.

Implements Proposal Section 27 + finished-goods inventory integration:
  usable_production = max(0, theoretical - maintenance - downtime - changeover - committed)
  available = usable_production + stock_on_hand
"""

from __future__ import annotations

import sqlite3
from datetime import date, timedelta

from fastapi import HTTPException

from cdde.config import current_week_start
from cdde.db import get_rules_map
from cdde.schemas import CapacityCreateIn, CapacityUpdateIn


def bucket_usable_production(row: sqlite3.Row | dict) -> float:
    return max(
        0.0,
        float(row["theoretical"])
        - float(row["maintenance"])
        - float(row["downtime"])
        - float(row["changeover"])
        - float(row["committed"]),
    )


def bucket_available(row: sqlite3.Row | dict) -> float:
    stock = float(row["stock_on_hand"]) if "stock_on_hand" in row.keys() else 0.0
    return round(bucket_usable_production(row) + stock, 2)


def enrich_capacity_row(row: sqlite3.Row) -> dict:
    d = dict(row)
    d["usable_production"] = round(bucket_usable_production(row), 2)
    d["available"] = bucket_available(row)
    return d


def list_capacities(
    conn: sqlite3.Connection,
    plant: str = "Plant 02",
    product: str | None = None,
) -> list[dict]:
    if product:
        rows = conn.execute(
            "SELECT * FROM capacities WHERE plant=? AND product=? ORDER BY production_date",
            (plant, product),
        ).fetchall()
    else:
        rows = conn.execute(
            "SELECT * FROM capacities WHERE plant=? ORDER BY product, production_date",
            (plant,),
        ).fetchall()
    return [enrich_capacity_row(r) for r in rows]


def resolve_bucket(
    conn: sqlite3.Connection,
    plant: str,
    product: str | None = None,
    production_date: str | None = None,
) -> dict:
    """Resolve an exact (plant, product, production_date) capacity bucket safely."""
    if product and production_date:
        row = conn.execute(
            "SELECT * FROM capacities WHERE plant=? AND product=? AND production_date=?",
            (plant, product, production_date),
        ).fetchone()
    elif product:
        row = conn.execute(
            "SELECT * FROM capacities WHERE plant=? AND product=? ORDER BY production_date LIMIT 1",
            (plant, product),
        ).fetchone()
    elif production_date:
        row = conn.execute(
            "SELECT * FROM capacities WHERE plant=? AND production_date=? ORDER BY product LIMIT 1",
            (plant, production_date),
        ).fetchone()
    else:
        row = conn.execute(
            "SELECT * FROM capacities WHERE plant=? ORDER BY product, production_date LIMIT 1",
            (plant,),
        ).fetchone()
    if row is None:
        raise HTTPException(
            404,
            f"No capacity bucket found for plant={plant}, product={product or 'any'}, date={production_date or 'any'}",
        )
    return enrich_capacity_row(row)


def create_capacity(conn: sqlite3.Connection, body: CapacityCreateIn) -> dict:
    if not conn.execute("SELECT 1 FROM plants WHERE name=?", (body.plant,)).fetchone():
        raise HTTPException(400, f"Unknown plant '{body.plant}'")
    if not conn.execute("SELECT 1 FROM products WHERE name=?", (body.product,)).fetchone():
        raise HTTPException(400, f"Unknown product '{body.product}'")
    try:
        conn.execute(
            """INSERT INTO capacities(
                plant, product, production_date, theoretical, maintenance,
                downtime, changeover, committed, stock_on_hand
            ) VALUES(?,?,?,?,?,?,?,?,?)""",
            (
                body.plant, body.product, body.production_date, body.theoretical,
                body.maintenance, body.downtime, body.changeover, body.committed,
                body.stock_on_hand,
            ),
        )
        conn.commit()
    except sqlite3.IntegrityError:
        raise HTTPException(409, "Capacity bucket already exists for this plant/product/date")
    return resolve_bucket(conn, body.plant, body.product, body.production_date)


def update_capacity(
    conn: sqlite3.Connection,
    plant: str,
    product: str,
    production_date: str,
    body: CapacityUpdateIn,
) -> dict:
    updates = body.model_dump(exclude_none=True)
    if not updates:
        raise HTTPException(400, "No capacity fields supplied for update")
    sets = ", ".join(f"{k}=?" for k in updates)
    vals = list(updates.values())
    cur = conn.execute(
        f"UPDATE capacities SET {sets} WHERE plant=? AND product=? AND production_date=?",
        (*vals, plant, product, production_date),
    )
    if cur.rowcount == 0:
        raise HTTPException(404, "Capacity bucket not found")
    conn.commit()
    return resolve_bucket(conn, plant, product, production_date)


def rolling_12_week(
    conn: sqlite3.Connection,
    plant: str = "Plant 02",
    product: str | None = None,
) -> dict:
    """Compute the rolling 12-week demand-vs-capacity view in exactly 2 SQL queries.

    Eliminates MVP v1.0's 36+ N+1 queries and adds:
    - Exact multi-product support
    - Weighted vs raw breakdown (Firm, Probable, Forecast)
    - Deferrable volume calculation (orders whose latest_date falls in W+1 or later)
    - Largest programme risk per week
    """
    rules = get_rules_map(conn)
    cw_firm = rules.get("cw_firm", 1.0)
    cw_prob = rules.get("cw_probable", 0.7)
    cw_fore = rules.get("cw_forecast", 0.3)
    amber_util = rules.get("amber_utilisation", 90.0) / 100.0

    # Query 1: capacity buckets
    if product:
        cap_rows = conn.execute(
            "SELECT * FROM capacities WHERE plant=? AND product=? ORDER BY product, production_date",
            (plant, product),
        ).fetchall()
    else:
        cap_rows = conn.execute(
            "SELECT * FROM capacities WHERE plant=? ORDER BY product, production_date",
            (plant,),
        ).fetchall()

    # Query 2: all open/active demands for this plant (and optional product)
    if product:
        dem_rows = conn.execute(
            """SELECT * FROM demands WHERE plant=? AND product=? AND status NOT IN ('Closed')
               ORDER BY required_date, demand_id""",
            (plant, product),
        ).fetchall()
    else:
        dem_rows = conn.execute(
            """SELECT * FROM demands WHERE plant=? AND status NOT IN ('Closed')
               ORDER BY required_date, demand_id""",
            (plant,),
        ).fetchall()

    # Group demands by (product, week_monday) in memory — O(D)
    dems_by_prod_week: dict[tuple[str, str], list[sqlite3.Row]] = {}
    first_week_by_prod: dict[str, str] = {}
    for b in cap_rows:
        first_week_by_prod.setdefault(b["product"], b["production_date"])

    for d in dem_rows:
        rem = max(0.0, float(d["quantity"]) - float(d["allocated"]))
        if rem <= 1e-6 and d["status"] == "Allocated":
            # Still count allocated volume under committed/historical view? No, committed reflects it
            pass
        req_dt = date.fromisoformat(d["required_date"])
        wk = current_week_start(req_dt).isoformat()
        first_wk = first_week_by_prod.get(d["product"])
        if first_wk and wk < first_wk:
            wk = first_wk  # Roll overdue backlog into current active week
        dems_by_prod_week.setdefault((d["product"], wk), []).append(d)

    weeks_out = []
    products_seen = []
    for b in cap_rows:
        prod = b["product"]
        if prod not in products_seen:
            products_seen.append(prod)
        wk = b["production_date"]
        wk_end = (date.fromisoformat(wk) + timedelta(days=6)).isoformat()
        dems = dems_by_prod_week.get((prod, wk), [])

        firm_raw = sum(float(d["quantity"]) for d in dems if d["confidence"] == "Firm")
        prob_raw = sum(float(d["quantity"]) for d in dems if d["confidence"] == "Probable")
        fore_raw = sum(float(d["quantity"]) for d in dems if d["confidence"] == "Forecast")

        firm_w = firm_raw * cw_firm
        prob_w = prob_raw * cw_prob
        fore_w = fore_raw * cw_fore
        planning = firm_w + prob_w + fore_w

        avail = bucket_available(b)
        shortfall = max(0.0, planning - avail)
        util_pct = (planning / avail * 100.0) if avail > 0 else (100.0 if planning > 0 else 0.0)

        if planning > avail:
            risk = "RED"
        elif avail > 0 and planning >= avail * amber_util:
            risk = "AMBER"
        else:
            risk = "GREEN"

        deferrable_qty = sum(
            max(0.0, float(d["quantity"]) - float(d["allocated"]))
            for d in dems
            if d["latest_date"] and d["latest_date"] > wk_end
        )

        worst = max(
            dems,
            key=lambda d: float(d["programme_days"]) * float(d["programme_cost_per_day"]),
            default=None,
        )
        worst_expo = (
            float(worst["programme_days"]) * float(worst["programme_cost_per_day"])
            if worst is not None
            else 0.0
        )

        weeks_out.append(
            {
                "product": prod,
                "week": wk,
                "week_end": wk_end,
                "theoretical": float(b["theoretical"]),
                "maintenance": float(b["maintenance"]),
                "downtime": float(b["downtime"]),
                "changeover": float(b["changeover"]),
                "committed": float(b["committed"]),
                "stock_on_hand": float(b["stock_on_hand"]),
                "available": avail,
                "firm_raw": round(firm_raw, 2),
                "probable_raw": round(prob_raw, 2),
                "forecast_raw": round(fore_raw, 2),
                "firm": round(firm_w, 2),
                "probable": round(prob_w, 2),
                "forecast": round(fore_w, 2),
                "planning": round(planning, 2),
                "shortfall": round(shortfall, 2),
                "utilisation_pct": round(util_pct, 1),
                "deferrable_qty": round(deferrable_qty, 2),
                "demand_count": len(dems),
                "risk": risk,
                "largest_risk": (
                    {
                        "demand_id": worst["demand_id"],
                        "name": worst["project_name"] or worst["customer_name"],
                        "quantity": float(worst["quantity"]),
                        "programme_days": float(worst["programme_days"]),
                        "programme_exposure": round(worst_expo, 2),
                    }
                    if worst is not None and worst_expo > 0
                    else None
                ),
            }
        )

    return {
        "plant": plant,
        "product": product,
        "products": products_seen,
        "today": current_week_start().isoformat(),
        "confidence_weights": {"Firm": cw_firm, "Probable": cw_prob, "Forecast": cw_fore},
        "weeks": weeks_out,
    }
