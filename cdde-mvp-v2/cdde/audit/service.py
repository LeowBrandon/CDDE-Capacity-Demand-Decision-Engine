"""Audit trail, 'What does the algorithm get wrong?' override analytics, and live KPI valuation."""

from __future__ import annotations

import csv
import io
import sqlite3
from collections import Counter

from fastapi import HTTPException

from cdde.db import get_rules_map
from cdde.schemas import KpiUpdateIn


def list_audits(
    conn: sqlite3.Connection,
    plant: str | None = None,
    action_type: str | None = None,
    review_only: bool = False,
    limit: int = 150,
) -> list[dict]:
    sql = "SELECT * FROM audits WHERE 1=1"
    args: list = []
    if plant:
        sql += " AND plant=?"
        args.append(plant)
    if action_type:
        sql += " AND action_type=?"
        args.append(action_type)
    if review_only:
        sql += " AND review_flag=1"
    sql += " ORDER BY id DESC LIMIT ?"
    args.append(limit)
    return [dict(r) for r in conn.execute(sql, args).fetchall()]


def compute_override_analytics(conn: sqlite3.Connection, plant: str | None = None) -> dict:
    """Implements Proposal Section 33: 'What does the algorithm get wrong?'"""
    rows = list_audits(conn, plant=plant, limit=1000)
    accepts = [r for r in rows if r["action_type"] == "Accept"]
    overrides = [r for r in rows if r["action_type"] == "Override"]
    total_decisions = len(accepts) + len(overrides)
    acceptance_rate = (len(accepts) / total_decisions * 100.0) if total_decisions > 0 else 100.0

    reason_counts = Counter(r["reason"] or "Unspecified" for r in overrides)
    pending_reviews = sum(1 for r in overrides if r["review_flag"] == 1 and r["review_status"] == "Pending")
    resolved_reviews = sum(1 for r in overrides if r["review_flag"] == 1 and r["review_status"] != "Pending")
    net_delta_rm = sum(float(r["delta_value"]) for r in overrides)

    return {
        "total_decisions": total_decisions,
        "accept_count": len(accepts),
        "override_count": len(overrides),
        "model_adoption_pct": round(acceptance_rate, 1),
        "adoption_target_pct": 80.0,
        "meets_adoption_target": acceptance_rate >= 80.0,
        "net_override_delta_rm": round(net_delta_rm, 2),
        "pending_rule6_reviews": pending_reviews,
        "resolved_rule6_reviews": resolved_reviews,
        "top_override_reasons": [
            {"reason": reason, "count": cnt}
            for reason, cnt in reason_counts.most_common(8)
        ],
    }


def export_audits_csv(conn: sqlite3.Connection, plant: str | None = None) -> str:
    rows = list_audits(conn, plant=plant, limit=5000)
    buf = io.StringIO()
    fields = [
        "id", "timestamp", "plant", "product", "production_date", "demand_id",
        "action_type", "recommended", "actual", "delta_value", "reason",
        "user", "user_role", "review_flag", "review_status", "reviewed_by", "review_notes",
    ]
    writer = csv.DictWriter(buf, fieldnames=fields, extrasaction="ignore")
    writer.writeheader()
    for r in rows:
        writer.writerow(r)
    return buf.getvalue()


def compute_kpi_dashboard(conn: sqlite3.Connection) -> dict:
    """Return Pilot KPI table + Annualised Economic Value proof (Proposal Sec 10, 11, 18, 52)."""
    rules = get_rules_map(conn)
    carry_rate = rules.get("inventory_carrying_rate_pct", 12.0) / 100.0
    prod_cost = rules.get("avg_production_cost_rm", 180.0)
    delay_cost = rules.get("avg_delay_cost_per_day_rm", 20000.0)

    rows = [dict(r) for r in conn.execute("SELECT * FROM kpis ORDER BY id").fetchall()]
    by_name = {r["name"]: r for r in rows}

    # Calculate Proposal Sections 10 & 52 annualised financial benefits
    inv_row = by_name.get("Excess inventory")
    inv_saved_m3 = max(0.0, float(inv_row["before_val"]) - float(inv_row["pilot_val"])) if inv_row else 0.0
    inv_annual_benefit = inv_saved_m3 * prod_cost * carry_rate

    margin_row = by_name.get("Lost contribution")
    margin_saved_mo = max(0.0, float(margin_row["before_val"]) - float(margin_row["pilot_val"])) if margin_row else 0.0
    margin_annual_benefit = margin_saved_mo * 12.0

    delay_row = by_name.get("Avoidable programme days")
    days_saved_mo = max(0.0, float(delay_row["before_val"]) - float(delay_row["pilot_val"])) if delay_row else 0.0
    delay_annual_benefit = days_saved_mo * delay_cost * 12.0

    total_annual_value = inv_annual_benefit + margin_annual_benefit + delay_annual_benefit

    enriched = []
    for r in rows:
        before = float(r["before_val"])
        pilot = float(r["pilot_val"])
        pct = ((pilot - before) / before * 100.0) if abs(before) > 1e-9 else 0.0
        improved = (pct < 0) if r["direction"] == "down" else (pct > 0)
        enriched.append(
            {
                **r,
                "change_pct": round(pct, 1),
                "improved": improved,
            }
        )

    analytics = compute_override_analytics(conn)

    # Live value protected from latest persisted recommendations
    live_prot = conn.execute(
        "SELECT COALESCE(SUM(contribution + programme_protected), 0) FROM allocations"
    ).fetchone()[0]

    return {
        "kpis": enriched,
        "economic_value": {
            "inventory_annual_rm": round(inv_annual_benefit, 2),
            "margin_annual_rm": round(margin_annual_benefit, 2),
            "programme_annual_rm": round(delay_annual_benefit, 2),
            "total_annual_rm": round(total_annual_value, 2),
            "proposal_conservative_benchmark_rm": 380000.0,
        },
        "live_decision_metrics": {
            "model_adoption_pct": analytics["model_adoption_pct"],
            "adoption_target_pct": 80.0,
            "total_decisions_recorded": analytics["total_decisions"],
            "pending_rule6_reviews": analytics["pending_rule6_reviews"],
            "latest_protected_value_rm": round(float(live_prot), 2),
        },
    }


def update_kpi(conn: sqlite3.Connection, kpi_id: int, body: KpiUpdateIn) -> dict:
    updates = body.model_dump(exclude_none=True)
    if not updates:
        raise HTTPException(400, "No KPI values provided")
    sets = ", ".join(f"{k}=?" for k in updates)
    cur = conn.execute(f"UPDATE kpis SET {sets} WHERE id=?", (*updates.values(), kpi_id))
    if cur.rowcount == 0:
        raise HTTPException(404, f"KPI #{kpi_id} not found")
    conn.commit()
    return compute_kpi_dashboard(conn)
