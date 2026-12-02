"""3-tier exact MILP allocation solver for CDDE MVP v2.0.

Solver selection order (automatically detected at runtime):
1. Google OR-Tools SCIP (`ortools.linear_solver.pywraplp`) — Proposal Section 32 target
2. SciPy MILP HiGHS (`scipy.optimize.milp`) — High-performance open-source MIP solver
3. Built-in Pure-Python Exact Branch-and-Bound MILP + Edmonds Laminar Polymatroid LP
   — Zero external dependencies, provably globally optimal for capacity + Rule 4
   Forecast cap + min contractual commitment + semi-continuous min batch +
   binary step-function programme-delay protection!

Every solver returns identical Solution objects with allocations, objective value,
marginal capacity shadow price (RM/m3), solver engine tag, and solve time (ms).
"""

from __future__ import annotations

import heapq
import time
from dataclasses import dataclass

from cdde.allocation.constraints import OptimizationItem, OptimizationProblem

# Detect optional third-party solvers once at module load
try:
    from ortools.linear_solver import pywraplp as _pywraplp  # type: ignore
except ImportError:
    _pywraplp = None

try:
    import numpy as _np  # type: ignore
    from scipy.optimize import Bounds as _SpBounds  # type: ignore
    from scipy.optimize import LinearConstraint as _SpLinCon
    from scipy.optimize import milp as _sp_milp
except ImportError:
    _np = None
    _sp_milp = None
    _SpBounds = None
    _SpLinCon = None


@dataclass
class OptimizationSolution:
    allocations: dict[str, float]
    objective_value: float
    shadow_price: float
    solver_engine: str
    solve_time_ms: float
    optimal: bool


def available_solver_name() -> str:
    if _pywraplp is not None:
        return "ortools-scip"
    if _sp_milp is not None:
        return "scipy-highs"
    return "builtin-exact-milp"


def _compute_shadow_price(problem: OptimizationProblem, allocs: dict[str, float]) -> float:
    """Estimate marginal value (RM/m3) of 1 additional m3 of plant capacity."""
    used = sum(allocs.values())
    if used < problem.capacity - 1e-4:
        return 0.0
    best_marginal = 0.0
    for it in problem.items:
        x = allocs.get(it.demand_id, 0.0)
        if x < it.remaining_qty - 1e-4:
            # Skip Forecast orders if Forecast cap is binding
            if it.confidence == "Forecast" and problem.forecast_cap is not None:
                fc_used = sum(allocs.get(o.demand_id, 0.0) for o in problem.items if o.confidence == "Forecast")
                if fc_used >= problem.forecast_cap - 1e-4:
                    continue
            if it.programme_mode == "threshold" and it.threshold_qty > 0 and x < it.threshold_qty:
                val = it.confidence_weight * (it.net_margin + it.programme_total / max(it.threshold_qty, 1e-9))
            else:
                prog_u = (it.programme_total / it.total_qty) if it.programme_mode == "proportional" else 0.0
                val = it.confidence_weight * (it.net_margin + prog_u)
            if val > best_marginal:
                best_marginal = val
    return round(best_marginal, 2)


# ------------------------------------------------------------------ Tier 1: OR-Tools SCIP

def _solve_ortools(problem: OptimizationProblem) -> OptimizationSolution | None:
    if _pywraplp is None:
        return None
    t0 = time.perf_counter()
    solver = _pywraplp.Solver.CreateSolver("SCIP")
    if solver is None:
        return None
    solver.SetTimeLimit(3000)

    x_vars = {}
    y_vars = {}
    z_vars = {}
    obj = solver.Objective()

    for it in problem.items:
        x = solver.NumVar(it.min_commitment, it.remaining_qty, f"x_{it.demand_id}")
        x_vars[it.demand_id] = x

        if it.programme_mode == "threshold" and it.programme_total > 0 and it.threshold_qty > 0:
            y = solver.BoolVar(f"y_{it.demand_id}")
            y_vars[it.demand_id] = y
            solver.Add(x >= it.threshold_qty * y)
            obj.SetCoefficient(x, it.confidence_weight * it.net_margin)
            obj.SetCoefficient(y, it.confidence_weight * it.programme_total)
        else:
            prog_u = (it.programme_total / it.total_qty) if it.programme_total > 0 else 0.0
            obj.SetCoefficient(x, it.confidence_weight * (it.net_margin + prog_u))

        if it.min_batch_size > 0 and it.min_commitment == 0:
            z = solver.BoolVar(f"z_{it.demand_id}")
            z_vars[it.demand_id] = z
            solver.Add(x >= it.min_batch_size * z)
            solver.Add(x <= it.remaining_qty * z)

    solver.Add(sum(x_vars.values()) <= problem.capacity)
    if problem.forecast_cap is not None:
        fc_vars = [x_vars[it.demand_id] for it in problem.items if it.confidence == "Forecast"]
        if fc_vars:
            solver.Add(sum(fc_vars) <= problem.forecast_cap)

    obj.SetMaximization()
    status = solver.Solve()
    if status not in (_pywraplp.Solver.OPTIMAL, _pywraplp.Solver.FEASIBLE):
        return None

    allocs = {it.demand_id: round(max(0.0, x_vars[it.demand_id].solution_value()), 4) for it in problem.items}
    elapsed = (time.perf_counter() - t0) * 1000.0
    return OptimizationSolution(
        allocations=allocs,
        objective_value=round(obj.Value(), 2),
        shadow_price=_compute_shadow_price(problem, allocs),
        solver_engine="ortools-scip",
        solve_time_ms=round(elapsed, 3),
        optimal=(status == _pywraplp.Solver.OPTIMAL),
    )


# ------------------------------------------------------------------ Tier 2: SciPy HiGHS MILP

def _solve_scipy(problem: OptimizationProblem) -> OptimizationSolution | None:
    if _sp_milp is None or _np is None:
        return None
    t0 = time.perf_counter()
    items = problem.items
    n = len(items)
    # Variables: [x_0..x_{n-1}, y_k (threshold binaries), z_m (min_batch binaries)]
    y_map: dict[int, int] = {}
    z_map: dict[int, int] = {}
    next_col = n
    for i, it in enumerate(items):
        if it.programme_mode == "threshold" and it.programme_total > 0 and it.threshold_qty > 0:
            y_map[i] = next_col
            next_col += 1
        if it.min_batch_size > 0 and it.min_commitment == 0:
            z_map[i] = next_col
            next_col += 1

    n_vars = next_col
    c = _np.zeros(n_vars, dtype=float)
    integrality = _np.zeros(n_vars, dtype=int)
    lb = _np.zeros(n_vars, dtype=float)
    ub = _np.ones(n_vars, dtype=float)

    for i, it in enumerate(items):
        lb[i] = it.min_commitment
        ub[i] = it.remaining_qty
        if i in y_map:
            c[i] = -(it.confidence_weight * it.net_margin)
            yc = y_map[i]
            c[yc] = -(it.confidence_weight * it.programme_total)
            integrality[yc] = 1
        else:
            prog_u = (it.programme_total / it.total_qty) if it.programme_total > 0 else 0.0
            c[i] = -(it.confidence_weight * (it.net_margin + prog_u))
        if i in z_map:
            integrality[z_map[i]] = 1

    rows_a = []
    rows_lb = []
    rows_ub = []

    # Total capacity constraint
    cap_row = _np.zeros(n_vars, dtype=float)
    cap_row[:n] = 1.0
    rows_a.append(cap_row)
    rows_lb.append(-_np.inf)
    rows_ub.append(problem.capacity)

    # Rule 4 Forecast cap
    if problem.forecast_cap is not None:
        fc_row = _np.zeros(n_vars, dtype=float)
        has_fc = False
        for i, it in enumerate(items):
            if it.confidence == "Forecast":
                fc_row[i] = 1.0
                has_fc = True
        if has_fc:
            rows_a.append(fc_row)
            rows_lb.append(-_np.inf)
            rows_ub.append(problem.forecast_cap)

    # Threshold constraints: x_i - threshold_qty * y_i >= 0
    for i, yc in y_map.items():
        r = _np.zeros(n_vars, dtype=float)
        r[i] = 1.0
        r[yc] = -items[i].threshold_qty
        rows_a.append(r)
        rows_lb.append(0.0)
        rows_ub.append(_np.inf)

    # Min batch constraints: x_i - B_i z_i >= 0  AND  x_i - U_i z_i <= 0
    for i, zc in z_map.items():
        r1 = _np.zeros(n_vars, dtype=float)
        r1[i] = 1.0
        r1[zc] = -items[i].min_batch_size
        rows_a.append(r1)
        rows_lb.append(0.0)
        rows_ub.append(_np.inf)

        r2 = _np.zeros(n_vars, dtype=float)
        r2[i] = 1.0
        r2[zc] = -items[i].remaining_qty
        rows_a.append(r2)
        rows_lb.append(-_np.inf)
        rows_ub.append(0.0)

    res = _sp_milp(
        c=c,
        integrality=integrality,
        bounds=_SpBounds(lb, ub),
        constraints=_SpLinCon(_np.vstack(rows_a), _np.array(rows_lb), _np.array(rows_ub)),
        options={"time_limit": 3.0},
    )
    if not res.success:
        return None

    allocs = {items[i].demand_id: round(max(0.0, float(res.x[i])), 4) for i in range(n)}
    elapsed = (time.perf_counter() - t0) * 1000.0
    return OptimizationSolution(
        allocations=allocs,
        objective_value=round(-float(res.fun), 2),
        shadow_price=_compute_shadow_price(problem, allocs),
        solver_engine="scipy-highs",
        solve_time_ms=round(elapsed, 3),
        optimal=True,
    )


# ------------------------------------------------------------------ Tier 3: Built-in Exact MILP
# Uses Edmonds' Laminar Polymatroid exact O(n log n) LP relaxation + Best-First Branch-and-Bound.

def _solve_laminar_lp_relaxation(
    items: list[OptimizationItem],
    capacity: float,
    forecast_cap: float | None,
    fixed_y: dict[int, int],
    fixed_z: dict[int, int],
) -> tuple[bool, float, list[float], list[float], list[float]]:
    """Solve the exact LP relaxation with capacity + Rule 4 Forecast cap in O(n log n).

    Returns (feasible, objective_ub, x_vals, y_vals, z_vals).
    """
    n = len(items)
    x = [0.0] * n
    y = [0.0] * n
    z = [0.0] * n
    fixed_bonus = 0.0

    used_cap = 0.0
    used_fc = 0.0

    # Segment format: (unit_value, tie_score, item_idx, max_delta, is_forecast, kind)
    # kind: 'linear' | 'thresh_seg1' | 'thresh_seg2'
    segments: list[tuple[float, float, int, float, bool, str]] = []

    for i, it in enumerate(items):
        is_fc = it.confidence == "Forecast"
        fz = fixed_z.get(i)
        fy = fixed_y.get(i)

        # If min_batch binary is fixed to 0 -> item excluded completely
        if fz == 0:
            if it.min_commitment > 1e-9 or fy == 1:
                return False, -1e18, x, y, z
            continue

        # Compute mandatory lower bound for this branch
        lb_i = it.min_commitment
        if fz == 1:
            lb_i = max(lb_i, it.min_batch_size)
        if fy == 1:
            lb_i = max(lb_i, it.threshold_qty)
            fixed_bonus += it.confidence_weight * it.programme_total
            y[i] = 1.0

        if lb_i > it.remaining_qty + 1e-9:
            return False, -1e18, x, y, z

        x[i] = lb_i
        used_cap += lb_i
        if is_fc:
            used_fc += lb_i

        # Upper bound for this branch
        ub_i = it.remaining_qty
        if fy == 0 and it.programme_mode == "threshold" and it.threshold_qty > 0:
            # If threshold is NOT claimed, we can still allocate up to remaining_qty
            # without receiving programme_total bonus.
            pass

        rem_i = max(0.0, ub_i - lb_i)
        has_thresh = it.programme_mode == "threshold" and it.programme_total > 0 and it.threshold_qty > 0

        if has_thresh:
            # Base linear value on already-forced lb_i
            fixed_bonus += lb_i * (it.confidence_weight * it.net_margin)
            if fy is None:
                # Relaxed y_i in [0, 1] with x_i >= T_i y_i:
                # Reaching T_i from lb_i unlocks full P_i over (T_i - lb_i) units!
                need_to_thresh = max(0.0, it.threshold_qty - lb_i)
                if need_to_thresh <= 1e-9:
                    # Already reached threshold purely from lb_i
                    fixed_bonus += it.confidence_weight * it.programme_total
                    y[i] = 1.0
                    if rem_i > 1e-9:
                        segments.append((it.confidence_weight * it.net_margin, it.priority_score, i, rem_i, is_fc, "thresh_seg2"))
                else:
                    seg1_rate = it.confidence_weight * (it.net_margin + it.programme_total / need_to_thresh)
                    segments.append((seg1_rate, it.priority_score, i, need_to_thresh, is_fc, "thresh_seg1"))
                    seg2_cap = max(0.0, ub_i - it.threshold_qty)
                    if seg2_cap > 1e-9:
                        segments.append((it.confidence_weight * it.net_margin, it.priority_score, i, seg2_cap, is_fc, "thresh_seg2"))
            else:
                # fy == 0 or fy == 1: linear margin only on remaining qty
                if rem_i > 1e-9:
                    segments.append((it.confidence_weight * it.net_margin, it.priority_score, i, rem_i, is_fc, "linear"))
        else:
            prog_u = (it.programme_total / it.total_qty) if it.programme_total > 0 else 0.0
            rate = it.confidence_weight * (it.net_margin + prog_u)
            fixed_bonus += lb_i * rate
            if rem_i > 1e-9:
                segments.append((rate, it.priority_score, i, rem_i, is_fc, "linear"))

    if used_cap > capacity + 1e-6:
        return False, -1e18, x, y, z
    if forecast_cap is not None and used_fc > forecast_cap + 1e-6:
        return False, -1e18, x, y, z

    rem_cap = max(0.0, capacity - used_cap)
    rem_fc = max(0.0, (forecast_cap - used_fc) if forecast_cap is not None else rem_cap)
    rem_fc = min(rem_fc, rem_cap)

    # Edmonds' Laminar Polymatroid Greedy: sort descending by unit value, tie-break by priority_score
    segments.sort(key=lambda s: (-s[0], -s[1]))
    obj = fixed_bonus

    for rate, _prio, idx, max_d, is_fc, kind in segments:
        if rate <= 0 or rem_cap <= 1e-9:
            continue
        limit = min(max_d, rem_cap, rem_fc) if is_fc else min(max_d, rem_cap)
        if limit <= 1e-9:
            continue
        x[idx] += limit
        obj += limit * rate
        rem_cap -= limit
        if is_fc:
            rem_fc -= limit
        else:
            rem_fc = min(rem_fc, rem_cap)

    # Derive implied relaxed y_i and z_i
    for i, it in enumerate(items):
        if i in fixed_y:
            y[i] = float(fixed_y[i])
        elif it.programme_mode == "threshold" and it.programme_total > 0 and it.threshold_qty > 0:
            y[i] = min(1.0, x[i] / it.threshold_qty)
        if i in fixed_z:
            z[i] = float(fixed_z[i])
        elif it.min_batch_size > 0 and it.min_commitment == 0:
            z[i] = 1.0 if x[i] >= it.min_batch_size - 1e-6 else (x[i] / it.min_batch_size)

    return True, obj, x, y, z


def _evaluate_exact_integer_objective(items: list[OptimizationItem], x: list[float]) -> float:
    total = 0.0
    for i, it in enumerate(items):
        xi = x[i]
        if it.programme_mode == "threshold" and it.programme_total > 0 and it.threshold_qty > 0:
            total += it.confidence_weight * (
                xi * it.net_margin + (it.programme_total if xi >= it.threshold_qty - 1e-6 else 0.0)
            )
        else:
            prog_u = (it.programme_total / it.total_qty) if it.programme_total > 0 else 0.0
            total += xi * it.confidence_weight * (it.net_margin + prog_u)
    return total


def _find_branch_candidate(
    items: list[OptimizationItem],
    x: list[float],
    fixed_y: dict[int, int],
    fixed_z: dict[int, int],
) -> tuple[str, int] | None:
    """Find the most fractional binary variable (threshold y_i or min_batch z_i)."""
    best: tuple[float, str, int] | None = None
    for i, it in enumerate(items):
        if (
            i not in fixed_y
            and it.programme_mode == "threshold"
            and it.programme_total > 0
            and it.threshold_qty > 0
        ):
            xi = x[i]
            if 1e-5 < xi < it.threshold_qty - 1e-5:
                frac = xi / it.threshold_qty
                score = abs(0.5 - frac)
                if best is None or score < best[0]:
                    best = (score, "y", i)
        if i not in fixed_z and it.min_batch_size > 0 and it.min_commitment == 0:
            xi = x[i]
            if 1e-5 < xi < it.min_batch_size - 1e-5:
                frac = xi / it.min_batch_size
                score = abs(0.5 - frac)
                if best is None or score < best[0]:
                    best = (score, "z", i)
    return (best[1], best[2]) if best is not None else None


def _solve_builtin_milp(problem: OptimizationProblem, time_limit_s: float = 2.0) -> OptimizationSolution:
    t0 = time.perf_counter()
    items = problem.items
    if not items or problem.capacity <= 1e-9:
        return OptimizationSolution(
            allocations={it.demand_id: 0.0 for it in items},
            objective_value=0.0,
            shadow_price=0.0,
            solver_engine="builtin-exact-milp",
            solve_time_ms=round((time.perf_counter() - t0) * 1000.0, 3),
            optimal=True,
        )

    feas, root_ub, root_x, _ry, _rz = _solve_laminar_lp_relaxation(
        items, problem.capacity, problem.forecast_cap, {}, {}
    )
    if not feas:
        return OptimizationSolution(
            allocations={it.demand_id: 0.0 for it in items},
            objective_value=0.0,
            shadow_price=0.0,
            solver_engine="builtin-exact-milp",
            solve_time_ms=round((time.perf_counter() - t0) * 1000.0, 3),
            optimal=False,
        )

    cand = _find_branch_candidate(items, root_x, {}, {})
    if cand is None:
        # Root LP relaxation is already integer-feasible -> provably globally optimal!
        exact_obj = _evaluate_exact_integer_objective(items, root_x)
        allocs = {items[i].demand_id: round(root_x[i], 4) for i in range(len(items))}
        return OptimizationSolution(
            allocations=allocs,
            objective_value=round(exact_obj, 2),
            shadow_price=_compute_shadow_price(problem, allocs),
            solver_engine="builtin-exact-milp",
            solve_time_ms=round((time.perf_counter() - t0) * 1000.0, 3),
            optimal=True,
        )

    best_obj = -1e18
    best_x = [0.0] * len(items)
    # Best-first priority queue: (-ub, node_id, fixed_y, fixed_z, cand)
    heap: list[tuple[float, int, dict[int, int], dict[int, int], tuple[str, int]]] = []
    node_id = 0
    heapq.heappush(heap, (-root_ub, node_id, {}, {}, cand))
    timed_out = False
    max_nodes = 4000

    while heap and node_id < max_nodes:
        if (time.perf_counter() - t0) > time_limit_s:
            timed_out = True
            break
        neg_ub, _, fy, fz, (var_kind, var_idx) = heapq.heappop(heap)
        if -neg_ub <= best_obj + 1e-6:
            break  # Remaining nodes cannot beat incumbent

        for branch_val in (1, 0):
            n_fy = dict(fy)
            n_fz = dict(fz)
            if var_kind == "y":
                n_fy[var_idx] = branch_val
            else:
                n_fz[var_idx] = branch_val

            ok, ub, x_sol, _, _ = _solve_laminar_lp_relaxation(
                items, problem.capacity, problem.forecast_cap, n_fy, n_fz
            )
            if not ok or ub <= best_obj + 1e-6:
                continue

            next_cand = _find_branch_candidate(items, x_sol, n_fy, n_fz)
            if next_cand is None:
                int_obj = _evaluate_exact_integer_objective(items, x_sol)
                if int_obj > best_obj + 1e-6:
                    best_obj = int_obj
                    best_x = list(x_sol)
            else:
                node_id += 1
                heapq.heappush(heap, (-ub, node_id, n_fy, n_fz, next_cand))

    allocs = {items[i].demand_id: round(max(0.0, best_x[i]), 4) for i in range(len(items))}
    elapsed = (time.perf_counter() - t0) * 1000.0
    return OptimizationSolution(
        allocations=allocs,
        objective_value=round(max(0.0, best_obj), 2),
        shadow_price=_compute_shadow_price(problem, allocs),
        solver_engine="builtin-exact-milp",
        solve_time_ms=round(elapsed, 3),
        optimal=not timed_out and node_id < max_nodes,
    )


def solve(problem: OptimizationProblem, prefer_engine: str | None = None) -> OptimizationSolution:
    """Solve the MILP allocation problem using the highest-tier available solver."""
    if prefer_engine == "builtin-exact-milp":
        return _solve_builtin_milp(problem)
    if prefer_engine != "scipy-highs":
        sol = _solve_ortools(problem)
        if sol is not None:
            return sol
    sol = _solve_scipy(problem)
    if sol is not None:
        return sol
    return _solve_builtin_milp(problem)
