"""Scenario Simulator service: evaluate custom allocations, generate presets, persist & compare."""

from __future__ import annotations

import json
import sqlite3
from datetime import date, datetime, timedelta

from fastapi import HTTPException

from cdde.allocation.scoring import compute_economic_metrics
from cdde.allocation.service import compute_bucket_allocation
from cdde.capacity.service import resolve_bucket
from cdde.db import get_rules_map
from cdde.schemas import ScenarioIn


def evaluate_scenario(conn: sqlite3.Connection, body: ScenarioIn, save: bool = True) -> dict:
    """Evaluate a what-if allocation against the bucket's live optimal recommendation."""
    bucket = resolve_bucket(
        conn, plant=body.plant, product=body.product, production_date=body.production_date
    )
    prod = bucket["product"]
    pdate = bucket["production_date"]
    available = float(bucket["available"])
    week_end = (date.fromisoformat(pdate) + timedelta(days=6)).isoformat()
    rules = get_rules_map(conn)

    # Always compare against the true optimal recommendation for this exact bucket
    rec = compute_bucket_allocation(
        conn,
        plant=body.plant,
        product=prod,
        production_date=pdate,
        programme_mode=body.programme_mode,
    )

    dem_rows = conn.execute(
        """SELECT * FROM demands
           WHERE plant=? AND product=? AND status NOT IN ('Closed') AND required_date <= ?""",
        (body.plant, prod, week_end),
    ).fetchall()
    dems = {r["demand_id"]: r for r in dem_rows}

    total_alloc = 0.0
    contribution = 0.0
    programme = 0.0
    expected_total = 0.0
    programme_at_risk = 0.0
    forecast_allocated = 0.0
    details = []

    for did, raw_q in body.allocations.items():
        if did not in dems:
            continue
        r = dems[did]
        rem_max = max(0.0, float(r["quantity"]) - float(r["allocated"]))
        if raw_q > rem_max + 1e-6:
            raise HTTPException(
                400,
                f"Scenario allocates {raw_q:,.0f} m3 to {did}, exceeding remaining demand ({rem_max:,.0f} m3)",
            )
        q = max(0.0, min(float(raw_q), rem_max))
        total_alloc += q
        if r["confidence"] == "Forecast":
            forecast_allocated += q
        econ = compute_economic_metrics(rules, r, q, mode_override=body.programme_mode)
        contribution += econ["contribution"]
        programme += econ["programme_protected"]
        expected_total += (econ["contribution"] + econ["programme_protected"]) * econ["confidence_weight"]
        programme_at_risk += econ["programme_at_risk"]
        details.append(
            {
                "demand_id": did,
                "name": r["project_name"] or r["customer_name"],
                "type": r["demand_type"],
                "confidence": r["confidence"],
                "requested": round(rem_max, 2),
                "allocated": round(q, 2),
                "contribution": econ["contribution"],
                "programme_protected": econ["programme_protected"],
                "programme_at_risk": econ["programme_at_risk"],
            }
        )

    # Also account for programme exposure at risk on unmentioned demands in this bucket
    mentioned = set(body.allocations.keys())
    for did, r in dems.items():
        if did not in mentioned:
            econ0 = compute_economic_metrics(rules, r, 0.0, mode_override=body.programme_mode)
            programme_at_risk += econ0["programme_at_risk"]

    if total_alloc > available + 1e-4:
        raise HTTPException(
            400,
            f"Scenario allocates {total_alloc:,.0f} m3, exceeding available capacity ({available:,.0f} m3)",
        )

    fc_cap_m3 = available * rules.get("forecast_capacity_cap_pct", 20.0) / 100.0
    fc_cap_exceeded = max(0.0, forecast_allocated - fc_cap_m3)

    total_value = contribution + programme
    rec_c = float(rec["contribution"])
    rec_p = float(rec["programme"])
    rec_t = float(rec["total_value"])
    delta_c = round(contribution - rec_c, 2)
    delta_p = round(programme - rec_p, 2)
    delta_t = round(total_value - rec_t, 2)

    scenario_id = None
    if save:
        cur = conn.execute(
            """INSERT INTO scenarios(
                run_time, name, plant, product, production_date, created_by,
                allocations_json, contribution, programme, total_value,
                vs_recommendation, vs_contribution, vs_programme
            ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (
                datetime.now().isoformat(), body.name, body.plant, prod, pdate,
                body.created_by, json.dumps(body.allocations),
                round(contribution, 2), round(programme, 2), round(total_value, 2),
                delta_t, delta_c, delta_p,
            ),
        )
        scenario_id = cur.lastrowid
        conn.commit()

    return {
        "id": scenario_id,
        "name": body.name,
        "plant": body.plant,
        "product": prod,
        "production_date": pdate,
        "capacity": round(available, 2),
        "allocated": round(total_alloc, 2),
        "utilisation_pct": round((total_alloc / available * 100.0) if available > 0 else 0.0, 1),
        "contribution": round(contribution, 2),
        "programme": round(programme, 2),
        "programme_at_risk": round(programme_at_risk, 2),
        "total_value": round(total_value, 2),
        "expected_total_value": round(expected_total, 2),
        "forecast_allocated_m3": round(forecast_allocated, 2),
        "forecast_cap_exceeded_m3": round(fc_cap_exceeded, 2),
        "recommendation": {
            "contribution": round(rec_c, 2),
            "programme": round(rec_p, 2),
            "total_value": round(rec_t, 2),
        },
        "delta": {
            "contribution": delta_c,
            "programme": delta_p,
            "total_value": delta_t,
        },
        "details": details,
    }


def generate_presets(
    conn: sqlite3.Connection,
    plant: str = "Plant 02",
    product: str | None = None,
    production_date: str | None = None,
    programme_mode: str = "auto",
) -> dict:
    """Build 3 instant side-by-side Proposal Sec 15/38 comparison presets:
    1. CDDE Optimal (Group Value MILP — respects Rule 4 & confidence weights)
    2. Scenario A: Margin-Only / External First (traditional local plant bias — Proposal Sec 6)
    3. Scenario B: Protect Project X + External First (Proposal Sec 6 manual allocation pattern)
    """
    optimal = compute_bucket_allocation(
        conn, plant=plant, product=product, production_date=production_date, programme_mode=programme_mode
    )
    cap = float(optimal["capacity"])
    allocs = optimal["allocations"]

    # Preset 1: System Optimal
    opt_map = {a["demand_id"]: a["recommended"] for a in allocs}

    # Preset 2: Margin-Only / External First (Firm first, then highest unit margin — traditional plant manager view)
    by_margin = sorted(
        allocs,
        key=lambda a: (0 if a["confidence"] == "Firm" else 1, -a["margin"]),
    )
    margin_map = {}
    rem = cap
    for a in by_margin:
        q = min(a["remaining_requested"], rem)
        margin_map[a["demand_id"]] = round(q, 2)
        rem = max(0.0, rem - q)

    # Preset 3: Proposal Sec 6 Pattern (Protect #1 Critical Internal Project, then highest-margin External)
    top_int = next((a["demand_id"] for a in allocs if a["type"] == "Internal" and a["programme_potential"] > 0), None)
    by_proposal_manual = sorted(
        allocs,
        key=lambda a: (
            0 if a["demand_id"] == top_int else 1,
            0 if a["confidence"] == "Firm" else 1,
            0 if a["type"] == "External" else 1,
            -a["margin"],
        ),
    )
    manual_map = {}
    rem = cap
    for a in by_proposal_manual:
        q = min(a["remaining_requested"], rem)
        manual_map[a["demand_id"]] = round(q, 2)
        rem = max(0.0, rem - q)

    presets = []
    for name, mapping in [
        ("CDDE Optimal (MILP)", opt_map),
        ("Scenario A: Margin-Only", margin_map),
        ("Scenario B: Top Project + Ext.", manual_map),
    ]:
        res = evaluate_scenario(
            conn,
            ScenarioIn(
                name=name,
                plant=optimal["plant"],
                product=optimal["product"],
                production_date=optimal["production_date"],
                allocations=mapping,
                programme_mode=programme_mode,
            ),
            save=False,
        )
        res["allocations"] = mapping
        presets.append(res)

    return {
        "plant": optimal["plant"],
        "product": optimal["product"],
        "production_date": optimal["production_date"],
        "capacity": cap,
        "presets": presets,
    }


def list_scenario_history(conn: sqlite3.Connection, plant: str | None = None, limit: int = 25) -> list[dict]:
    if plant:
        rows = conn.execute(
            "SELECT * FROM scenarios WHERE plant=? ORDER BY id DESC LIMIT ?",
            (plant, limit),
        ).fetchall()
    else:
        rows = conn.execute("SELECT * FROM scenarios ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
    out = []
    for r in rows:
        d = dict(r)
        d["allocations"] = json.loads(d.pop("allocations_json") or "{}")
        out.append(d)
    return out
