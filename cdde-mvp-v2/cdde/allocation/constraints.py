"""Structured constraint builders for the CDDE MILP allocation engine.

Translates demand rows + configurable business rules into solver-agnostic
OptimizationItem and OptimizationProblem dataclasses.
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from typing import Mapping

from cdde.allocation.scoring import compute_priority_breakdown, confidence_weight


@dataclass(frozen=True)
class OptimizationItem:
    index: int
    demand_id: str
    name: str
    confidence: str
    confidence_weight: float
    remaining_qty: float
    total_qty: float
    already_allocated: float
    net_margin: float
    programme_total: float
    programme_mode: str  # 'proportional' | 'threshold'
    threshold_qty: float  # additional qty required to trigger step protection
    min_commitment: float
    min_batch_size: float
    priority_score: float


@dataclass(frozen=True)
class OptimizationProblem:
    capacity: float
    forecast_cap: float | None  # Rule 4 cap in m3 (None if disabled)
    items: list[OptimizationItem]


def build_problem(
    rows: list[sqlite3.Row],
    available_capacity: float,
    rules: Mapping[str, float],
    programme_mode: str = "auto",
    enforce_forecast_cap: bool = True,
    enforce_min_batch: bool = True,
    enforce_min_commitment: bool = True,
) -> OptimizationProblem:
    fc_pct = max(0.0, min(100.0, rules.get("forecast_capacity_cap_pct", 20.0)))
    forecast_cap = (available_capacity * fc_pct / 100.0) if enforce_forecast_cap else None

    items: list[OptimizationItem] = []
    for idx, r in enumerate(rows):
        total_qty = max(1e-9, float(r["quantity"]))
        already = max(0.0, float(r["allocated"]))
        rem_qty = max(0.0, total_qty - already)
        if rem_qty <= 1e-6:
            continue

        cw = confidence_weight(rules, r["confidence"])
        op_pen = float(r["operational_penalty"]) if "operational_penalty" in r.keys() else 0.0
        net_margin = float(r["margin_per_unit"]) - op_pen
        prog_total = float(r["programme_days"]) * float(r["programme_cost_per_day"])

        pmode = r["programme_mode"] if programme_mode == "auto" else programme_mode
        crit_pct = float(r["critical_fulfilment_pct"]) if "critical_fulfilment_pct" in r.keys() else 90.0
        raw_thresh = (crit_pct / 100.0) * total_qty
        if pmode == "threshold" and prog_total > 0:
            if already >= raw_thresh - 1e-6:
                # Already met critical threshold in earlier allocation
                thresh_qty = 0.0
                prog_total = 0.0
            else:
                thresh_qty = min(rem_qty, max(0.0, raw_thresh - already))
        else:
            thresh_qty = 0.0

        min_commit = (
            min(rem_qty, max(0.0, float(r["min_commitment"]) - already))
            if enforce_min_commitment
            else 0.0
        )
        min_batch = (
            min(rem_qty, max(0.0, float(r["min_batch_size"])))
            if enforce_min_batch
            else 0.0
        )
        # If min_commitment is already >= min_batch, semi-continuous binary isn't needed
        if min_commit >= min_batch:
            min_batch = 0.0

        pb = compute_priority_breakdown(rules, r)
        items.append(
            OptimizationItem(
                index=idx,
                demand_id=r["demand_id"],
                name=r["project_name"] or r["customer_name"],
                confidence=r["confidence"],
                confidence_weight=cw,
                remaining_qty=rem_qty,
                total_qty=total_qty,
                already_allocated=already,
                net_margin=net_margin,
                programme_total=prog_total,
                programme_mode=pmode,
                threshold_qty=thresh_qty,
                min_commitment=min_commit,
                min_batch_size=min_batch,
                priority_score=pb["score"],
            )
        )

    # Guard against infeasible hard min_commitments exceeding plant capacity
    total_min_commit = sum(it.min_commitment for it in items)
    if total_min_commit > available_capacity + 1e-6 and total_min_commit > 0:
        scale = available_capacity / total_min_commit
        items = [
            OptimizationItem(
                **{**it.__dict__, "min_commitment": round(it.min_commitment * scale, 4)}
            )
            for it in items
        ]

    # Guard against infeasible forecast min_commitments exceeding forecast_cap
    if forecast_cap is not None:
        fc_min = sum(it.min_commitment for it in items if it.confidence == "Forecast")
        if fc_min > forecast_cap + 1e-6 and fc_min > 0:
            scale = forecast_cap / fc_min
            items = [
                OptimizationItem(
                    **{
                        **it.__dict__,
                        "min_commitment": round(it.min_commitment * scale, 4)
                        if it.confidence == "Forecast"
                        else it.min_commitment,
                    }
                )
                for it in items
            ]

    return OptimizationProblem(
        capacity=max(0.0, available_capacity),
        forecast_cap=forecast_cap,
        items=items,
    )
