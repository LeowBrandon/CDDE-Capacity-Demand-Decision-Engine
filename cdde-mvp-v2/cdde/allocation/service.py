"""Allocation workflow service: compute recommendations, persist runs, approve, override, review."""

from __future__ import annotations

import json
import sqlite3
import uuid
from datetime import date, datetime, timedelta

from fastapi import HTTPException

from cdde.allocation.constraints import build_problem
from cdde.allocation.optimizer import solve
from cdde.allocation.scoring import (
    build_decision_narrative,
    compute_economic_metrics,
    compute_priority_breakdown,
    confidence_weight,
)
from cdde.capacity.service import resolve_bucket
from cdde.db import get_rules_map
from cdde.schemas import ApproveAllocationIn, OverrideIn, ReviewResolutionIn


def compute_bucket_allocation(
    conn: sqlite3.Connection,
    plant: str,
    product: str | None = None,
    production_date: str | None = None,
    programme_mode: str = "auto",
    enforce_forecast_cap: bool = True,
    enforce_min_batch: bool = True,
    enforce_min_commitment: bool = True,
) -> dict:
    """Pure read-only computation of optimal constrained-capacity allocation for a bucket.

    Zero DB writes — safe to invoke from GET endpoints!
    """
    bucket = resolve_bucket(conn, plant=plant, product=product, production_date=production_date)
    prod = bucket["product"]
    pdate = bucket["production_date"]
    available = float(bucket["available"])
    week_end = (date.fromisoformat(pdate) + timedelta(days=6)).isoformat()
    rules = get_rules_map(conn)

    rows = conn.execute(
        """SELECT * FROM demands
           WHERE plant=? AND product=? AND status NOT IN ('Closed')
             AND required_date <= ?
           ORDER BY required_date, demand_id""",
        (plant, prod, week_end),
    ).fetchall()

    # Only demands with remaining unallocated quantity compete for remaining capacity
    active_rows = [r for r in rows if (float(r["quantity"]) - float(r["allocated"])) > 1e-6]

    if not active_rows:
        return {
            "plant": plant,
            "product": prod,
            "production_date": pdate,
            "week_end": week_end,
            "capacity": round(available, 2),
            "usable_production": bucket["usable_production"],
            "stock_on_hand": bucket["stock_on_hand"],
            "planning_demand": 0.0,
            "firm_demand": 0.0,
            "shortage": 0.0,
            "forecast_cap_m3": round(available * rules.get("forecast_capacity_cap_pct", 20.0) / 100.0, 2),
            "rule": "Rule 1 - Capacity sufficient (no open demand)",
            "solver_engine": "none",
            "solve_time_ms": 0.0,
            "shadow_price": 0.0,
            "programme_mode": programme_mode,
            "allocations": [],
            "contribution": 0.0,
            "programme": 0.0,
            "total_value": 0.0,
            "allocated_total": 0.0,
        }

    firm_demand = sum(
        max(0.0, float(r["quantity"]) - float(r["allocated"]))
        for r in active_rows
        if r["confidence"] == "Firm"
    )
    planning_demand = sum(
        max(0.0, float(r["quantity"]) - float(r["allocated"])) * confidence_weight(rules, r["confidence"])
        for r in active_rows
    )
    raw_demand = sum(max(0.0, float(r["quantity"]) - float(r["allocated"])) for r in active_rows)

    problem = build_problem(
        active_rows,
        available_capacity=available,
        rules=rules,
        programme_mode=programme_mode,
        enforce_forecast_cap=enforce_forecast_cap,
        enforce_min_batch=enforce_min_batch,
        enforce_min_commitment=enforce_min_commitment,
    )
    solution = solve(problem)

    rule = (
        "Rule 2 - Capacity constrained, MILP optimisation run"
        if raw_demand > available + 1e-6 or planning_demand > available + 1e-6
        else "Rule 1 - Capacity sufficient, allocate normally"
    )

    fc_cap = problem.forecast_cap
    fc_allocated = sum(
        solution.allocations.get(r["demand_id"], 0.0)
        for r in active_rows
        if r["confidence"] == "Forecast"
    )
    fc_binding = fc_cap is not None and fc_allocated >= fc_cap - 1e-3

    allocations = []
    total_contrib = 0.0
    total_prog = 0.0
    total_alloc = 0.0

    for r in active_rows:
        did = r["demand_id"]
        rem_qty = max(0.0, float(r["quantity"]) - float(r["allocated"]))
        rec_qty = round(min(rem_qty, max(0.0, solution.allocations.get(did, 0.0))), 2)
        econ = compute_economic_metrics(rules, r, rec_qty, mode_override=programme_mode)
        pb = compute_priority_breakdown(rules, r)

        if rec_qty >= rem_qty - 1e-4:
            action = "Allocate"
        elif rec_qty > 1e-4:
            action = "Partial"
        else:
            action = "Defer"

        can_defer_safely = bool(r["latest_date"] and r["latest_date"] > week_end)
        is_fc_capped = r["confidence"] == "Forecast" and fc_binding and rec_qty < rem_qty - 1e-4
        name = r["project_name"] or r["customer_name"]
        narrative = build_decision_narrative(
            name=name,
            action=action,
            recommended=rec_qty,
            remaining_requested=rem_qty,
            econ=econ,
            shadow_price=solution.shadow_price,
            can_defer_safely=can_defer_safely,
            forecast_capped=is_fc_capped,
        )

        total_contrib += econ["contribution"]
        total_prog += econ["programme_protected"]
        total_alloc += rec_qty

        allocations.append(
            {
                "demand_id": did,
                "name": name,
                "type": r["demand_type"],
                "product": r["product"],
                "quantity": float(r["quantity"]),
                "already_allocated": float(r["allocated"]),
                "remaining_requested": round(rem_qty, 2),
                "recommended": rec_qty,
                "shortfall": round(max(0.0, rem_qty - rec_qty), 2),
                "margin": float(r["margin_per_unit"]),
                "operational_penalty": float(r["operational_penalty"]),
                "min_commitment": float(r["min_commitment"]),
                "min_batch_size": float(r["min_batch_size"]),
                "contribution": econ["contribution"],
                "programme_potential": econ["programme_potential"],
                "programme_protected": econ["programme_protected"],
                "programme_at_risk": econ["programme_at_risk"],
                "programme_mode": econ["programme_mode"],
                "threshold_met": econ["threshold_met"],
                "unit_economic_value": econ["unit_economic_value"],
                "expected_unit_value": econ["expected_unit_value"],
                "score": pb["score"],
                "score_breakdown": pb,
                "confidence": r["confidence"],
                "required_date": r["required_date"],
                "latest_date": r["latest_date"],
                "can_defer_safely": can_defer_safely,
                "forecast_capped": is_fc_capped,
                "action": action,
                "why": narrative,
            }
        )

    # Sort consistently by operational action + expected economic value + priority score
    action_rank = {"Allocate": 0, "Partial": 1, "Defer": 2}
    allocations.sort(
        key=lambda a: (action_rank.get(a["action"], 3), -a["expected_unit_value"], -a["score"])
    )

    return {
        "plant": plant,
        "product": prod,
        "production_date": pdate,
        "week_end": week_end,
        "capacity": round(available, 2),
        "usable_production": bucket["usable_production"],
        "stock_on_hand": bucket["stock_on_hand"],
        "firm_demand": round(firm_demand, 2),
        "planning_demand": round(planning_demand, 2),
        "raw_demand": round(raw_demand, 2),
        "shortage": round(max(0.0, planning_demand - available), 2),
        "raw_shortage": round(max(0.0, raw_demand - available), 2),
        "forecast_cap_m3": round(fc_cap, 2) if fc_cap is not None else None,
        "forecast_allocated_m3": round(fc_allocated, 2),
        "forecast_cap_binding": fc_binding,
        "rule": rule,
        "solver_engine": solution.solver_engine,
        "solve_time_ms": solution.solve_time_ms,
        "optimal": solution.optimal,
        "shadow_price": solution.shadow_price,
        "programme_mode": programme_mode,
        "allocations": allocations,
        "allocated_total": round(total_alloc, 2),
        "contribution": round(total_contrib, 2),
        "programme": round(total_prog, 2),
        "total_value": round(total_contrib + total_prog, 2),
    }


def persist_allocation_run(conn: sqlite3.Connection, result: dict, user: str = "system") -> str:
    run_id = f"RUN-{uuid.uuid4().hex[:8].upper()}"
    now = datetime.now().isoformat()
    conn.execute(
        "DELETE FROM allocations WHERE plant=? AND product=? AND production_date=?",
        (result["plant"], result["product"], result["production_date"]),
    )
    for a in result["allocations"]:
        conn.execute(
            """INSERT INTO allocations(
                run_id, run_time, plant, product, production_date, solver_engine,
                programme_mode, demand_id, recommended, score, economic_value_per_unit,
                contribution, programme_protected, decision, decided_by, reason, explanation_json
            ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (
                run_id, now, result["plant"], result["product"], result["production_date"],
                result["solver_engine"], result["programme_mode"], a["demand_id"],
                a["recommended"], a["score"], a["unit_economic_value"],
                a["contribution"], a["programme_protected"], a["action"], user,
                result["rule"], json.dumps({"why": a["why"], "score_breakdown": a["score_breakdown"]}),
            ),
        )
    conn.commit()
    result["run_id"] = run_id
    return run_id


def get_latest_recommendation(
    conn: sqlite3.Connection,
    plant: str = "Plant 02",
    product: str | None = None,
    production_date: str | None = None,
) -> dict:
    """Return latest persisted recommendation for bucket, or compute read-only if none yet."""
    bucket = resolve_bucket(conn, plant=plant, product=product, production_date=production_date)
    rows = conn.execute(
        """SELECT * FROM allocations
           WHERE plant=? AND product=? AND production_date=?
           ORDER BY id ASC""",
        (plant, bucket["product"], bucket["production_date"]),
    ).fetchall()
    if not rows:
        return compute_bucket_allocation(
            conn, plant=plant, product=bucket["product"], production_date=bucket["production_date"]
        )
    allocs = []
    tc = tp = ta = 0.0
    for r in rows:
        d = dict(r)
        expl = json.loads(d.pop("explanation_json") or "{}")
        d["why"] = expl.get("why", "")
        d["score_breakdown"] = expl.get("score_breakdown", {})
        tc += float(d["contribution"])
        tp += float(d["programme_protected"])
        ta += float(d["recommended"])
        allocs.append(d)
    return {
        "plant": plant,
        "product": bucket["product"],
        "production_date": bucket["production_date"],
        "capacity": bucket["available"],
        "run_id": rows[0]["run_id"],
        "solver_engine": rows[0]["solver_engine"],
        "programme_mode": rows[0]["programme_mode"],
        "allocated_total": round(ta, 2),
        "contribution": round(tc, 2),
        "programme": round(tp, 2),
        "total_value": round(tc + tp, 2),
        "allocations": allocs,
    }


def approve_recommendation(
    conn: sqlite3.Connection,
    body: ApproveAllocationIn,
    actor: dict,
) -> dict:
    """Idempotently commit a recommendation, update demand statuses + committed capacity, and audit every decision."""
    bucket = resolve_bucket(
        conn, plant=body.plant, product=body.product, production_date=body.production_date
    )
    rows = conn.execute(
        """SELECT * FROM allocations
           WHERE plant=? AND product=? AND production_date=?
           ORDER BY id ASC""",
        (bucket["plant"], bucket["product"], bucket["production_date"]),
    ).fetchall()
    if not rows:
        result = compute_bucket_allocation(
            conn, plant=bucket["plant"], product=bucket["product"], production_date=bucket["production_date"]
        )
        persist_allocation_run(conn, result, user=actor["username"])
        rows = conn.execute(
            """SELECT * FROM allocations
               WHERE plant=? AND product=? AND production_date=?
               ORDER BY id ASC""",
            (bucket["plant"], bucket["product"], bucket["production_date"]),
        ).fetchall()

    now = datetime.now().isoformat()
    committed_delta = 0.0
    accepted_count = 0
    user_label = body.user or actor["username"]

    for a in rows:
        if a["decision"] == "Accepted":
            continue  # Idempotent: do not double-commit!
        dem = conn.execute("SELECT * FROM demands WHERE demand_id=?", (a["demand_id"],)).fetchone()
        if dem is None:
            continue
        rec_qty = float(a["recommended"])
        new_allocated = min(float(dem["quantity"]), float(dem["allocated"]) + rec_qty)
        actual_added = max(0.0, new_allocated - float(dem["allocated"]))

        if new_allocated >= float(dem["quantity"]) - 1e-4:
            new_status = "Allocated"
        elif new_allocated > 1e-4:
            new_status = "Partial"
        else:
            new_status = "Deferred"

        conn.execute(
            "UPDATE demands SET allocated=?, status=?, updated_at=? WHERE demand_id=?",
            (round(new_allocated, 2), new_status, now, a["demand_id"]),
        )
        conn.execute(
            "UPDATE allocations SET decision='Accepted', decided_by=?, reason=? WHERE id=?",
            (user_label, "Supervisor accepted recommendation", a["id"]),
        )
        # Audit EVERY accepted allocation (fixing v1.0 missing audit trail on Accept!)
        conn.execute(
            """INSERT INTO audits(
                timestamp, plant, product, production_date, demand_id, action_type,
                recommended, actual, delta_value, reason, user, user_role, review_flag, review_status
            ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (
                now, bucket["plant"], bucket["product"], bucket["production_date"],
                a["demand_id"], "Accept", rec_qty, rec_qty, 0.0,
                f"Accepted recommendation ({new_status})", user_label, actor["role"], 0, "None",
            ),
        )
        committed_delta += actual_added
        accepted_count += 1

    if committed_delta > 0:
        conn.execute(
            """UPDATE capacities SET committed = committed + ?
               WHERE plant=? AND product=? AND production_date=?""",
            (round(committed_delta, 2), bucket["plant"], bucket["product"], bucket["production_date"]),
        )
    conn.commit()
    return {
        "ok": True,
        "accepted": accepted_count,
        "committed_added_m3": round(committed_delta, 2),
        "plant": bucket["plant"],
        "product": bucket["product"],
        "production_date": bucket["production_date"],
    }


def override_allocation(
    conn: sqlite3.Connection,
    body: OverrideIn,
    actor: dict,
) -> dict:
    """Record a supervisor override with mandatory Rule 5 reason, capacity guard, and Rule 6 review flag."""
    if not body.reason.strip():
        raise HTTPException(400, "Rule 5 - A reason is required for every supervisor override")

    dem = conn.execute("SELECT * FROM demands WHERE demand_id=?", (body.demand_id,)).fetchone()
    if dem is None:
        raise HTTPException(404, f"Demand '{body.demand_id}' not found")

    if body.actual > float(dem["quantity"]) + 1e-6:
        raise HTTPException(
            400,
            f"Cannot allocate {body.actual:,.0f} m3: exceeds requested quantity ({dem['quantity']:,.0f} m3)",
        )

    rec_row = conn.execute(
        """SELECT * FROM allocations WHERE demand_id=?
           ORDER BY id DESC LIMIT 1""",
        (body.demand_id,),
    ).fetchone()
    if rec_row is None:
        # Compute on the fly so supervisor can override seamlessly
        bucket = resolve_bucket(conn, plant=dem["plant"], product=dem["product"], production_date=body.production_date)
        computed = compute_bucket_allocation(
            conn, plant=bucket["plant"], product=bucket["product"], production_date=bucket["production_date"]
        )
        persist_allocation_run(conn, computed, user="system")
        rec_row = conn.execute(
            "SELECT * FROM allocations WHERE demand_id=? ORDER BY id DESC LIMIT 1",
            (body.demand_id,),
        ).fetchone()
        if rec_row is None:
            raise HTTPException(404, "No active allocation recommendation found for this demand")

    plant = rec_row["plant"]
    product = rec_row["product"]
    pdate = rec_row["production_date"]
    bucket = resolve_bucket(conn, plant=plant, product=product, production_date=pdate)

    # Capacity guard: check whether override pushes bucket total above available capacity
    other_rec = conn.execute(
        """SELECT COALESCE(SUM(recommended), 0) FROM allocations
           WHERE plant=? AND product=? AND production_date=? AND demand_id != ?""",
        (plant, product, pdate, body.demand_id),
    ).fetchone()[0]
    projected_total = float(other_rec) + body.actual
    over_capacity_by = max(0.0, projected_total - float(bucket["available"]))
    if over_capacity_by > 1e-4 and not body.allow_over_capacity:
        raise HTTPException(
            400,
            f"Override pushes bucket allocation to {projected_total:,.0f} m3, exceeding available "
            f"capacity ({bucket['available']:,.0f} m3) by {over_capacity_by:,.0f} m3. "
            f"Reduce another order or confirm capacity expansion.",
        )

    rules = get_rules_map(conn)
    rec_qty = float(rec_row["recommended"])
    econ_rec = compute_economic_metrics(rules, dem, rec_qty, mode_override=rec_row["programme_mode"])
    econ_act = compute_economic_metrics(rules, dem, body.actual, mode_override=rec_row["programme_mode"])
    delta_value = round(econ_act["total_value"] - econ_rec["total_value"], 2)

    xt = rules.get("extreme_tradeoff_threshold", 100000.0)
    review_flag = 1 if abs(delta_value) >= xt else 0
    review_status = "Pending" if review_flag else "None"

    now = datetime.now().isoformat()
    user_label = body.user or actor["username"]
    cur = conn.execute(
        """INSERT INTO audits(
            timestamp, plant, product, production_date, demand_id, action_type,
            recommended, actual, delta_value, reason, user, user_role, review_flag, review_status
        ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
        (
            now, plant, product, pdate, body.demand_id, "Override",
            rec_qty, body.actual, delta_value, body.reason.strip(),
            user_label, actor["role"], review_flag, review_status,
        ),
    )
    audit_id = cur.lastrowid

    # Update demand status cleanly (never mark 0 as Allocated!)
    if body.actual >= float(dem["quantity"]) - 1e-4:
        new_status = "Allocated"
    elif body.actual > 1e-4:
        new_status = "Partial"
    else:
        new_status = "Deferred"

    old_allocated = float(dem["allocated"])
    conn.execute(
        "UPDATE demands SET allocated=?, status=?, updated_at=? WHERE demand_id=?",
        (round(body.actual, 2), new_status, now, body.demand_id),
    )
    conn.execute(
        "UPDATE allocations SET decision='Overridden', recommended=?, decided_by=?, reason=? WHERE id=?",
        (round(body.actual, 2), user_label, body.reason.strip(), rec_row["id"]),
    )
    committed_change = body.actual - old_allocated
    if abs(committed_change) > 1e-6:
        conn.execute(
            """UPDATE capacities SET committed = MAX(0, committed + ?)
               WHERE plant=? AND product=? AND production_date=?""",
            (round(committed_change, 2), plant, product, pdate),
        )
    conn.commit()

    return {
        "ok": True,
        "audit_id": audit_id,
        "demand_id": body.demand_id,
        "recommended": rec_qty,
        "actual": body.actual,
        "new_status": new_status,
        "delta_value": delta_value,
        "delta_contribution": round(econ_act["contribution"] - econ_rec["contribution"], 2),
        "delta_programme": round(econ_act["programme_protected"] - econ_rec["programme_protected"], 2),
        "review_required": bool(review_flag),
        "review_status": review_status,
        "over_capacity_by": round(over_capacity_by, 2),
    }


def resolve_rule6_review(
    conn: sqlite3.Connection,
    audit_id: int,
    body: ReviewResolutionIn,
    actor: dict,
) -> dict:
    """Cross-Functional Allocation Review resolution workflow for Rule 6 extreme trade-offs."""
    row = conn.execute("SELECT * FROM audits WHERE id=?", (audit_id,)).fetchone()
    if row is None:
        raise HTTPException(404, f"Audit record #{audit_id} not found")
    if not row["review_flag"]:
        raise HTTPException(400, "Audit record is not flagged for Rule 6 Cross-Functional Review")

    now = datetime.now().isoformat()
    reviewer = body.reviewer or actor["username"]
    conn.execute(
        """UPDATE audits
           SET review_status=?, reviewed_by=?, review_notes=?, reviewed_at=?
           WHERE id=?""",
        (body.decision, reviewer, body.notes.strip(), now, audit_id),
    )

    # If Cross-Functional Committee REVERTS the override, restore recommended quantity!
    if body.decision == "Reverted":
        dem = conn.execute("SELECT * FROM demands WHERE demand_id=?", (row["demand_id"],)).fetchone()
        if dem is not None:
            restored = min(float(dem["quantity"]), float(row["recommended"]))
            new_status = "Allocated" if restored >= float(dem["quantity"]) - 1e-4 else ("Partial" if restored > 0 else "Deferred")
            delta_commit = restored - float(dem["allocated"])
            conn.execute(
                "UPDATE demands SET allocated=?, status=?, updated_at=? WHERE demand_id=?",
                (round(restored, 2), new_status, now, row["demand_id"]),
            )
            if row["production_date"] and row["product"]:
                conn.execute(
                    """UPDATE capacities SET committed = MAX(0, committed + ?)
                       WHERE plant=? AND product=? AND production_date=?""",
                    (round(delta_commit, 2), row["plant"], row["product"], row["production_date"]),
                )

    conn.execute(
        """INSERT INTO audits(
            timestamp, plant, product, production_date, demand_id, action_type,
            recommended, actual, delta_value, reason, user, user_role, review_flag, review_status,
            reviewed_by, review_notes, reviewed_at
        ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
        (
            now, row["plant"], row["product"], row["production_date"], row["demand_id"], "Review",
            row["recommended"], row["recommended"] if body.decision == "Reverted" else row["actual"],
            0.0 if body.decision == "Reverted" else row["delta_value"],
            f"Rule 6 Review {body.decision}: {body.notes.strip()}",
            reviewer, actor["role"], 0, body.decision, reviewer, body.notes.strip(), now,
        ),
    )
    conn.commit()
    return {"ok": True, "audit_id": audit_id, "review_status": body.decision, "reviewed_by": reviewer}
