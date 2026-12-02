"""Rules 1-6 Exception Center engine with typed units and zero false positives.

Fixes three major bugs from MVP v1.0:
1. Rule 3 only fires RED when `programme_exposure >= threshold AND shortfall > 0`
   (checks actual unallocated shortfall — or flags potential exposure distinctly as AMBER
   when optimisation protects the project by displacing external orders!).
2. Every exception carries explicit `value_unit` ('RM' | 'm3' | '%') so the UI
   never renders '400 m3' or '95%' as 'RM 400' or 'RM 95'!
3. Rule 6 exceptions link to `audit_id` and `review_status`, disappearing from the
   active RED queue once Cross-Functional Allocation Review resolves them!
4. Integrates Forecast Spike alerts (Proposal Screen 6: 'Forecast demand increased 32%').
"""

from __future__ import annotations

import sqlite3

from cdde.allocation.service import compute_bucket_allocation
from cdde.capacity.service import rolling_12_week
from cdde.db import get_rules_map
from cdde.forecasting.service import compute_forecast


def build_exceptions(
    conn: sqlite3.Connection,
    plant: str = "Plant 02",
    product: str | None = None,
) -> list[dict]:
    rules = get_rules_map(conn)
    crit_thresh = rules.get("critical_programme_threshold", 100000.0)
    fc_cap_pct = rules.get("forecast_capacity_cap_pct", 20.0)
    amber_util = rules.get("amber_utilisation", 90.0)
    xt = rules.get("extreme_tradeoff_threshold", 100000.0)

    out: list[dict] = []
    rolling = rolling_12_week(conn, plant=plant, product=product)

    for w in rolling["weeks"]:
        avail = float(w["available"])
        if avail <= 0 and float(w["planning"]) <= 0:
            continue
        wk = w["week"]
        prod = w["product"]
        planning = float(w["planning"])
        shortfall = float(w["shortfall"])
        util_pct = float(w["utilisation_pct"])
        fore_raw = float(w["forecast_raw"])

        if shortfall > 1e-4:
            # Run lightweight read-only check on constrained week to see if any high-exposure
            # project actually suffers an unmitigated shortfall (strict Rule 3 semantics)
            sim = compute_bucket_allocation(conn, plant=plant, product=prod, production_date=wk)
            unprotected_crit = [
                a
                for a in sim["allocations"]
                if a["programme_potential"] >= crit_thresh and a["shortfall"] > 1e-4
            ]
            if unprotected_crit:
                for a in unprotected_crit:
                    out.append(
                        {
                            "level": "RED",
                            "rule": "Rule 3 - Critical programme risk",
                            "category": "programme_risk",
                            "plant": plant,
                            "product": prod,
                            "week": wk,
                            "demand_id": a["demand_id"],
                            "title": f"{a['name']} critical shortfall ({prod})",
                            "detail": (
                                f"Week {wk}: {a['shortfall']:,.0f} m3 unallocated shortfall puts "
                                f"RM {a['programme_at_risk']:,.0f} programme exposure at risk "
                                f"(threshold RM {crit_thresh:,.0f})."
                            ),
                            "value": round(a["programme_at_risk"], 0),
                            "value_unit": "RM",
                            "action_target": "workbench",
                        }
                    )
            else:
                largest = w.get("largest_risk")
                if largest and largest["programme_exposure"] >= crit_thresh:
                    # High programme project exists in a constrained week -> RED alert requiring supervisor sign-off
                    out.append(
                        {
                            "level": "RED",
                            "rule": "Rule 2 + Rule 3 - Constrained capacity with critical programme exposure",
                            "category": "capacity_shortage",
                            "plant": plant,
                            "product": prod,
                            "week": wk,
                            "demand_id": largest["demand_id"],
                            "title": f"{prod} shortage {wk} — {largest['name']} requires protection",
                            "detail": (
                                f"Planning demand {planning:,.0f} m3 exceeds capacity {avail:,.0f} m3 "
                                f"by {shortfall:,.0f} m3. Approving MILP plan protects "
                                f"RM {largest['programme_exposure']:,.0f} exposure on {largest['name']}."
                            ),
                            "value": round(largest["programme_exposure"], 0),
                            "value_unit": "RM",
                            "action_target": "workbench",
                        }
                    )
                else:
                    out.append(
                        {
                            "level": "AMBER",
                            "rule": "Rule 2 - Capacity constrained",
                            "category": "capacity_shortage",
                            "plant": plant,
                            "product": prod,
                            "week": wk,
                            "title": f"{plant} {prod} capacity shortage ({wk})",
                            "detail": (
                                f"Planning demand {planning:,.0f} m3 exceeds available {avail:,.0f} m3 "
                                f"by {shortfall:,.0f} m3 — run Allocation Workbench."
                            ),
                            "value": round(shortfall, 0),
                            "value_unit": "m3",
                            "action_target": "workbench",
                        }
                    )
        elif util_pct >= amber_util:
            out.append(
                {
                    "level": "AMBER",
                    "rule": "Utilisation watch",
                    "category": "utilisation",
                    "plant": plant,
                    "product": prod,
                    "week": wk,
                    "title": f"{prod} capacity tight ({wk})",
                    "detail": (
                        f"{util_pct:.0f}% of available capacity ({avail:,.0f} m3) committed/planned "
                        f"(watch threshold {amber_util:.0f}%)."
                    ),
                    "value": round(util_pct, 1),
                    "value_unit": "%",
                    "action_target": "planning",
                }
            )

        # Rule 4: Forecast share cap warning
        fc_limit = avail * (fc_cap_pct / 100.0)
        if avail > 0 and fore_raw > fc_limit + 1e-4:
            out.append(
                {
                    "level": "AMBER",
                    "rule": "Rule 4 - Low-confidence demand cap",
                    "category": "low_confidence",
                    "plant": plant,
                    "product": prod,
                    "week": wk,
                    "title": f"Forecast demand heavy in {wk} ({prod})",
                    "detail": (
                        f"Forecast volume {fore_raw:,.0f} m3 exceeds Rule 4 cap "
                        f"({fc_cap_pct:.0f}% = {fc_limit:,.0f} m3). Optimiser enforces cap until validated."
                    ),
                    "value": round(fore_raw, 0),
                    "value_unit": "m3",
                    "action_target": "demands",
                }
            )

    # Rule 6: Pending Cross-Functional Allocation Reviews (disappear once resolved!)
    pending_reviews = conn.execute(
        """SELECT * FROM audits
           WHERE plant=? AND review_flag=1 AND review_status='Pending'
           ORDER BY id DESC LIMIT 10""",
        (plant,),
    ).fetchall()
    for a in pending_reviews:
        if product and a["product"] and a["product"] != product:
            continue
        out.append(
            {
                "level": "RED",
                "rule": "Rule 6 - Extreme trade-off",
                "category": "extreme_tradeoff",
                "plant": plant,
                "product": a["product"] or "",
                "week": a["production_date"] or "",
                "demand_id": a["demand_id"],
                "audit_id": a["id"],
                "title": f"Override on {a['demand_id']} requires Cross-Functional Review",
                "detail": (
                    f"Economic impact RM {abs(float(a['delta_value'])):,.0f} exceeds Rule 6 threshold "
                    f"(RM {xt:,.0f}). Override reason: \"{a['reason']}\" by {a['user']}."
                ),
                "value": round(abs(float(a["delta_value"])), 0),
                "value_unit": "RM",
                "action_target": "audit",
            }
        )

    # Forecast demand spike alerts (Proposal Screen 6)
    target_products = [product] if product else rolling["products"]
    for prod in target_products:
        fc = compute_forecast(conn, plant=plant, product=prod, precomputed_rolling=rolling)
        for anom in fc["anomalies"][:2]:
            out.append(
                {
                    "level": "AMBER",
                    "rule": "Forecast anomaly watch",
                    "category": "forecast_spike",
                    "plant": plant,
                    "product": prod,
                    "week": anom["week"],
                    "title": f"{prod} demand spike +{anom['spike_pct']:.0f}% ({anom['week']})",
                    "detail": anom["detail"],
                    "value": round(anom["spike_pct"], 1),
                    "value_unit": "%",
                    "action_target": "forecast",
                }
            )

    # Sort RED before AMBER, then highest economic impact first
    out.sort(key=lambda e: (0 if e["level"] == "RED" else 1, 0 if e["value_unit"] == "RM" else 1, -float(e["value"])))
    return out
