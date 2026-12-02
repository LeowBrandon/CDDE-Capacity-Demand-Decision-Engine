"""Exact mathematical optimality tests for the CDDE v2.0 3-tier MILP allocation engine."""

from __future__ import annotations

from cdde.allocation.constraints import OptimizationItem, OptimizationProblem
from cdde.allocation.optimizer import solve


def _item(
    did: str,
    qty: float,
    margin: float,
    prog_total: float = 0.0,
    confidence: str = "Firm",
    cw: float = 1.0,
    mode: str = "proportional",
    thresh_pct: float = 100.0,
    min_commit: float = 0.0,
    min_batch: float = 0.0,
    score: float = 50.0,
) -> OptimizationItem:
    return OptimizationItem(
        index=0,
        demand_id=did,
        name=did,
        confidence=confidence,
        confidence_weight=cw,
        remaining_qty=qty,
        total_qty=qty,
        already_allocated=0.0,
        net_margin=margin,
        programme_total=prog_total,
        programme_mode=mode,
        threshold_qty=(thresh_pct / 100.0) * qty if mode == "threshold" and prog_total > 0 else 0.0,
        min_commitment=min_commit,
        min_batch_size=min_batch,
        priority_score=score,
    )


def test_proposal_worked_example_exact_optimum():
    """Proposal Sec 6/30: Capacity 2,000 m3 -> Project X (900) + Project Y (600) + External B (500) = RM415k."""
    prob = OptimizationProblem(
        capacity=2000.0,
        forecast_cap=400.0,
        items=[
            _item("EXT-A", 800, 120, 0),
            _item("EXT-B", 700, 140, 0),
            _item("INT-X", 900, 90, 161000),
            _item("INT-Y", 600, 105, 40000),
        ],
    )
    sol = solve(prob)
    assert sol.optimal is True
    assert sol.allocations["INT-X"] == 900.0
    assert sol.allocations["INT-Y"] == 600.0
    assert sol.allocations["EXT-B"] == 500.0
    assert sol.allocations["EXT-A"] == 0.0
    # Contribution: 81k + 63k + 70k = 214k; Programme: 161k + 40k = 201k -> Total = 415k
    assert abs(sol.objective_value - 415000.0) < 1.0
    # Marginal shadow price must equal External B's margin (RM140/m3), since B is the marginal unsatisfied unit
    assert sol.shadow_price == 140.0


def test_rule4_forecast_capacity_cap_enforced():
    """Rule 4: High-margin Forecast demand must NEVER exceed forecast_cap (e.g. 20% = 200 m3)."""
    prob = OptimizationProblem(
        capacity=1000.0,
        forecast_cap=200.0,  # 20% cap
        items=[
            _item("FC-HIGH", 800, 500, 0, confidence="Forecast", cw=0.3),  # effective 150/m3 > Firm 100/m3!
            _item("FIRM-1", 900, 100, 0, confidence="Firm", cw=1.0),
        ],
    )
    sol = solve(prob)
    assert sol.optimal is True
    assert sol.allocations["FC-HIGH"] == 200.0  # Strictly capped at 20%!
    assert sol.allocations["FIRM-1"] == 800.0


def test_threshold_step_programme_protection_avoids_wasteful_partial():
    """Critical-path step-function MILP: if only 500 m3 available and Project X needs 900 m3 to save delay,
    giving Project X 500 m3 saves RM 0 delay! MILP must allocate 500 m3 to External B (RM140/m3) instead!"""
    prob = OptimizationProblem(
        capacity=500.0,
        forecast_cap=100.0,
        items=[
            _item("INT-X", 900, 90, 161000, mode="threshold", thresh_pct=90.0),  # needs 810 m3 > 500 cap
            _item("EXT-B", 700, 140, 0, mode="proportional"),
        ],
    )
    sol = solve(prob)
    assert sol.optimal is True
    assert sol.allocations["INT-X"] == 0.0
    assert sol.allocations["EXT-B"] == 500.0
    assert abs(sol.objective_value - 70000.0) < 1.0


def test_threshold_milp_picks_achievable_project_over_unachievable_bigger_project():
    """With 650 m3 capacity: Project Big needs 900 m3 (RM161k), Project Small needs 600 m3 (RM60k).
    LP relaxation prefers Big, but exact MILP must allocate Small (600 m3) + 50 m3 to External!"""
    prob = OptimizationProblem(
        capacity=650.0,
        forecast_cap=130.0,
        items=[
            _item("BIG", 900, 90, 161000, mode="threshold", thresh_pct=100.0),
            _item("SMALL", 600, 100, 60000, mode="threshold", thresh_pct=100.0),
            _item("EXT", 500, 120, 0),
        ],
    )
    sol = solve(prob)
    assert sol.optimal is True
    assert sol.allocations["SMALL"] == 600.0
    assert sol.allocations["EXT"] == 50.0
    assert sol.allocations["BIG"] == 0.0
    # 600*100 + 60,000 + 50*120 = 126,000
    assert abs(sol.objective_value - 126000.0) < 1.0


def test_min_batch_semi_continuous_constraint():
    """Min batch size 200 m3: when only 150 m3 remains after filling top order,
    semi-continuous order must get 0 (skip) instead of an unproducible 150 m3 partial batch!"""
    prob = OptimizationProblem(
        capacity=550.0,
        forecast_cap=110.0,
        items=[
            _item("TOP", 400, 200, 0),
            _item("BATCHED", 500, 150, 0, min_batch=200.0),  # needs >= 200 or 0
            _item("FLEX", 500, 120, 0, min_batch=0.0),
        ],
    )
    sol = solve(prob)
    assert sol.optimal is True
    # Option A: TOP 400 (80k) + FLEX 150 (18k) = 98k
    # Option B: TOP 350 (70k) + BATCHED 200 (30k) = 100k  <-- EXACT MILP BEATS GREEDY BY +RM2,000!
    assert sol.allocations["BATCHED"] == 200.0
    assert sol.allocations["TOP"] == 350.0
    assert abs(sol.objective_value - 100000.0) < 1.0


def test_min_contractual_commitment_respected():
    """Minimum contractual commitment forces at least min_commit m3 to contracted customer."""
    prob = OptimizationProblem(
        capacity=1000.0,
        forecast_cap=200.0,
        items=[
            _item("HIGH", 900, 160, 0),
            _item("CONTRACTED", 500, 100, 0, min_commit=250.0),
        ],
    )
    sol = solve(prob)
    assert sol.optimal is True
    assert sol.allocations["CONTRACTED"] == 250.0
    assert sol.allocations["HIGH"] == 750.0
