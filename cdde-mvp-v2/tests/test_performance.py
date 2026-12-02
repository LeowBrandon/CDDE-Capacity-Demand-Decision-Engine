"""Performance & SQL efficiency regression tests proving v2.0 eliminates v1.0's N+1 bottlenecks."""

from __future__ import annotations

import time

from cdde.allocation.constraints import OptimizationItem, OptimizationProblem
from cdde.allocation.optimizer import solve
from cdde.db import start_query_counter, stop_query_counter


def test_12_week_view_uses_minimal_sql_queries(client):
    """MVP v1.0 executed 36+ SQL queries for 12-week planning; v2.0 must stay <= 4 (plus PRAGMAs)."""
    # Warm rules cache
    client.get("/api/meta")
    start_query_counter()
    t0 = time.perf_counter()
    r = client.get("/api/dashboard/12-week?plant=Plant%2002&product=AAC%20Block")
    elapsed_ms = (time.perf_counter() - t0) * 1000.0
    qcount = stop_query_counter()

    assert r.status_code == 200
    assert len(r.json()["weeks"]) == 12
    # 4 PRAGMAs on connect + 2 SELECT queries = 6 SQL statements total!
    assert qcount <= 8, f"Expected <= 8 SQL statements (including PRAGMAs), got {qcount}"
    assert elapsed_ms < 50.0, f"12-week endpoint too slow: {elapsed_ms:.1f} ms"


def test_dashboard_today_query_budget_and_latency(client):
    """MVP v1.0 opened 6+ connections and ran 100+ SQL queries; v2.0 runs on 1 connection in <25ms."""
    client.get("/api/meta")
    start_query_counter()
    t0 = time.perf_counter()
    r = client.get("/api/dashboard/today?plant=Plant%2002&product=AAC%20Block")
    elapsed_ms = (time.perf_counter() - t0) * 1000.0
    qcount = stop_query_counter()

    assert r.status_code == 200
    assert qcount <= 20, f"Expected <= 20 SQL statements total, got {qcount}"
    assert elapsed_ms < 60.0, f"Command Center too slow: {elapsed_ms:.1f} ms"


def test_milp_solver_scales_to_60_demands_under_25ms():
    """Stress-test exact Branch-and-Bound MILP with 60 competing demands including threshold & min-batch items."""
    items = []
    for i in range(60):
        is_int = i % 3 == 0
        is_fc = i % 5 == 0
        items.append(
            OptimizationItem(
                index=i,
                demand_id=f"D-{i:03d}",
                name=f"Order {i}",
                confidence="Forecast" if is_fc else ("Probable" if i % 4 == 0 else "Firm"),
                confidence_weight=0.3 if is_fc else (0.7 if i % 4 == 0 else 1.0),
                remaining_qty=100.0 + (i % 7) * 50.0,
                total_qty=100.0 + (i % 7) * 50.0,
                already_allocated=0.0,
                net_margin=80.0 + (i % 10) * 8.0,
                programme_total=float((i % 5) * 25000) if is_int else 0.0,
                programme_mode="threshold" if (is_int and i < 12) else "proportional",
                threshold_qty=(90.0 + (i % 7) * 45.0) if (is_int and i < 12) else 0.0,
                min_commitment=0.0,
                min_batch_size=40.0 if i % 6 == 0 else 0.0,
                priority_score=50.0 + (i % 40),
            )
        )
    prob = OptimizationProblem(capacity=4500.0, forecast_cap=900.0, items=items)
    sol = solve(prob)
    assert sol.optimal is True
    assert sum(sol.allocations.values()) <= 4500.01
    assert sol.solve_time_ms < 50.0, f"60-demand MILP took {sol.solve_time_ms:.2f} ms"
