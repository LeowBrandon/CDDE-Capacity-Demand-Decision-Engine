"""Transparent multi-factor priority scoring and economic value breakdown.

Fixes two major flaws from MVP v1.0:
1. Eliminates the hard RM100/m3 margin cap that flattened RM105, RM120, RM130, RM140
   into identical margin points; uses configurable `margin_scale_rm` (default RM200/m3).
2. Eliminates the double confidence-weighting bug (`cw^2` on programme exposure).
3. Explicitly subtracts `operational_penalty` per Proposal Section 4.1.
4. Produces an explainable factor-by-factor breakdown + plain-English rationale.
"""

from __future__ import annotations

import sqlite3
from typing import Mapping


def confidence_weight(rules: Mapping[str, float], confidence: str) -> float:
    return {
        "Firm": rules.get("cw_firm", 1.0),
        "Probable": rules.get("cw_probable", 0.7),
        "Forecast": rules.get("cw_forecast", 0.3),
    }.get(confidence, 1.0)


def compute_priority_breakdown(rules: Mapping[str, float], row: sqlite3.Row | dict) -> dict:
    """Calculate Proposal Sec 4.1 Priority Score with calibrated 0-100 factor scores."""
    wm = rules.get("w_margin", 0.35)
    wu = rules.get("w_urgency", 0.20)
    wp = rules.get("w_programme", 0.30)
    wc = rules.get("w_contractual", 0.15)
    margin_scale = max(1.0, rules.get("margin_scale_rm", 200.0))
    prog_scale = max(1.0, rules.get("programme_scale_rm", 200000.0))

    margin = float(row["margin_per_unit"])
    op_pen = float(row["operational_penalty"]) if "operational_penalty" in row.keys() else 0.0
    net_margin = max(0.0, margin - op_pen)
    prog_total = float(row["programme_days"]) * float(row["programme_cost_per_day"])
    urgency = max(0.0, min(100.0, float(row["urgency_score"])))
    contractual = max(0.0, min(100.0, float(row["contractual_priority"])))

    margin_pts = min(100.0, (net_margin / margin_scale) * 100.0)
    prog_pts = min(100.0, (prog_total / prog_scale) * 100.0)
    penalty_pts = min(20.0, (op_pen / margin_scale) * 100.0)

    weighted_margin = wm * margin_pts
    weighted_urgency = wu * urgency
    weighted_prog = wp * prog_pts
    weighted_contractual = wc * contractual

    total = max(0.0, weighted_margin + weighted_urgency + weighted_prog + weighted_contractual - penalty_pts)

    return {
        "score": round(total, 1),
        "margin_pts": round(margin_pts, 1),
        "urgency_pts": round(urgency, 1),
        "programme_pts": round(prog_pts, 1),
        "contractual_pts": round(contractual, 1),
        "penalty_pts": round(penalty_pts, 1),
        "weighted": {
            "margin": round(weighted_margin, 1),
            "urgency": round(weighted_urgency, 1),
            "programme": round(weighted_prog, 1),
            "contractual": round(weighted_contractual, 1),
            "penalty": round(-penalty_pts, 1),
        },
    }


def compute_economic_metrics(
    rules: Mapping[str, float],
    row: sqlite3.Row | dict,
    allocated_qty: float,
    mode_override: str = "auto",
) -> dict:
    """Compute exact commercial contribution & avoided programme exposure for a given allocation.

    Supports both:
    - 'proportional': avoided programme exposure scales linearly with allocated / quantity
    - 'threshold': full programme exposure is avoided only when cumulative allocation
      reaches `critical_fulfilment_pct`% of requested quantity (realistic critical-path step)
    """
    qty = max(1e-9, float(row["quantity"]))
    already = float(row["allocated"]) if "allocated" in row.keys() else 0.0
    margin = float(row["margin_per_unit"])
    op_pen = float(row["operational_penalty"]) if "operational_penalty" in row.keys() else 0.0
    net_margin = margin - op_pen
    prog_total = float(row["programme_days"]) * float(row["programme_cost_per_day"])
    mode = (
        (row["programme_mode"] if "programme_mode" in row.keys() else "proportional")
        if mode_override == "auto"
        else mode_override
    )
    crit_pct = float(row["critical_fulfilment_pct"]) if "critical_fulfilment_pct" in row.keys() else 90.0

    contribution = allocated_qty * net_margin
    if prog_total <= 0:
        protected = 0.0
        threshold_met = True
    elif mode == "threshold":
        threshold_qty = (crit_pct / 100.0) * qty
        already_met = already >= threshold_qty - 1e-6
        now_met = (already + allocated_qty) >= threshold_qty - 1e-6
        protected = prog_total if (now_met and not already_met) else 0.0
        threshold_met = now_met
    else:
        protected = prog_total * min(1.0, allocated_qty / qty)
        threshold_met = allocated_qty >= qty - 1e-6

    cw = confidence_weight(rules, row["confidence"])
    unit_prog = prog_total / qty
    unweighted_unit_value = net_margin + unit_prog
    # Single clean confidence weighting (NO double-weighting!)
    expected_unit_value = unweighted_unit_value * cw

    return {
        "net_margin_per_unit": round(net_margin, 2),
        "programme_potential": round(prog_total, 2),
        "programme_protected": round(protected, 2),
        "programme_at_risk": round(max(0.0, prog_total - protected), 2),
        "contribution": round(contribution, 2),
        "total_value": round(contribution + protected, 2),
        "unit_economic_value": round(unweighted_unit_value, 2),
        "expected_unit_value": round(expected_unit_value, 2),
        "confidence_weight": cw,
        "programme_mode": mode,
        "threshold_met": threshold_met,
    }


def build_decision_narrative(
    name: str,
    action: str,
    recommended: float,
    remaining_requested: float,
    econ: dict,
    shadow_price: float,
    can_defer_safely: bool,
    forecast_capped: bool,
) -> str:
    """Generate a plain-English 'Why?' explanation for plant supervisors (Proposal Sec 6 & 33)."""
    if action == "Allocate":
        if econ["programme_protected"] > 0:
            return (
                f"Full allocation ({recommended:,.0f} m³): protects RM {econ['programme_protected']:,.0f} "
                f"programme exposure + RM {econ['contribution']:,.0f} contribution "
                f"(RM {econ['unit_economic_value']:,.2f}/m³ total economic value)."
            )
        return (
            f"Full allocation ({recommended:,.0f} m³): strong commercial contribution "
            f"(RM {econ['net_margin_per_unit']:,.0f}/m³, total RM {econ['contribution']:,.0f}) "
            f"above marginal capacity value (RM {shadow_price:,.2f}/m³)."
        )
    if action == "Partial":
        note = " Slack to latest acceptable date allows shifting remainder to next week." if can_defer_safely else ""
        if forecast_capped:
            return (
                f"Partial ({recommended:,.0f}/{remaining_requested:,.0f} m³): constrained by Rule 4 "
                f"Forecast capacity cap to protect firm capacity.{note}"
            )
        return (
            f"Partial ({recommended:,.0f}/{remaining_requested:,.0f} m³): marginal capacity order at "
            f"RM {econ['unit_economic_value']:,.2f}/m³; higher-value orders absorbed remaining capacity.{note}"
        )
    # Defer
    if forecast_capped:
        return (
            f"Deferred (0/{remaining_requested:,.0f} m³): Forecast demand held back under Rule 4 "
            f"capacity cap until validated to Firm/Probable."
        )
    defer_hint = " Latest date allows deferral into next week without site delay." if can_defer_safely else " Requires supervisor review or reschedule."
    return (
        f"Deferred (0/{remaining_requested:,.0f} m³): expected economic value RM {econ['expected_unit_value']:,.2f}/m³ "
        f"ranked below marginal plant capacity value (RM {shadow_price:,.2f}/m³).{defer_hint}"
    )
