"""Core REST API, multi-product isolation, governance RBAC, and workflow tests."""

from __future__ import annotations


def test_health_and_meta(client):
    h = client.get("/api/health")
    assert h.status_code == 200
    assert h.json()["version"] == "2.0.0"
    assert "x-process-time-ms" in h.headers

    m = client.get("/api/meta").json()
    assert "Plant 02" in m["plants"] and "Plant 05" in m["plants"]
    assert "AAC Block" in m["plant_products"]["Plant 02"]
    assert "AAC Panel" in m["plant_products"]["Plant 02"]
    assert "Ready-Mix" in m["plant_products"]["Plant 05"]
    assert "Precast Beam" in m["plant_products"]["Plant 05"]


def test_dashboard_today_is_read_only_and_protects_project_x(client):
    """GET /api/dashboard/today must NEVER write to allocations table and must protect Project X."""
    r = client.get("/api/dashboard/today?plant=Plant%2002&product=AAC%20Block")
    assert r.status_code == 200
    d = r.json()
    assert d["capacity"] == 2000.0
    assert d["rule"].startswith("Rule 2")
    rec_map = {a["demand_id"]: a for a in d["recommendation"]["allocations"]}
    assert rec_map["INT-X01"]["recommended"] == 900.0
    assert rec_map["INT-X01"]["programme_protected"] == 161000.0
    assert rec_map["INT-Y01"]["recommended"] == 600.0
    assert rec_map["EXT-B01"]["recommended"] == 500.0
    assert d["recommendation"]["total_value"] == 415000.0
    assert d["shadow_price"] == 140.0

    # Verify priority score distinguishes RM140 External B from RM120 External A (fixes v1.0 RM100 cap bug!)
    assert rec_map["EXT-B01"]["score_breakdown"]["margin_pts"] > rec_map["EXT-A01"]["score_breakdown"]["margin_pts"]

    # Verify GET did NOT mutate the allocations table (read-only guarantee)
    from cdde.db import get_db

    with get_db() as conn:
        cnt = conn.execute("SELECT COUNT(*) FROM allocations").fetchone()[0]
        assert cnt == 0


def test_multi_product_isolation_same_plant(client):
    """Plant 02 AAC Block and AAC Panel must optimize independently without collision."""
    r1 = client.post("/api/allocation/run?plant=Plant%2002&product=AAC%20Block")
    r2 = client.post("/api/allocation/run?plant=Plant%2002&product=AAC%20Panel")
    assert r1.status_code == 200 and r2.status_code == 200
    assert r1.json()["product"] == "AAC Block"
    assert r2.json()["product"] == "AAC Panel"
    assert all(a["product"] == "AAC Block" for a in r1.json()["allocations"])
    assert all(a["product"] == "AAC Panel" for a in r2.json()["allocations"])


def test_approve_is_idempotent_updates_committed_and_writes_audit(client):
    """Accepting twice must NOT double-commit demand, must write Accept audit records, and must NOT mark 0 m3 as Allocated."""
    client.post("/api/allocation/run?plant=Plant%2002&product=AAC%20Block")
    r1 = client.post("/api/allocation/approve?plant=Plant%2002&product=AAC%20Block")
    assert r1.status_code == 200
    assert r1.json()["accepted"] > 0
    assert r1.json()["committed_added_m3"] == 2000.0

    # Second call must be strictly idempotent!
    r2 = client.post("/api/allocation/approve?plant=Plant%2002&product=AAC%20Block")
    assert r2.status_code == 200
    assert r2.json()["accepted"] == 0
    assert r2.json()["committed_added_m3"] == 0.0

    # Deferred order (EXT-A01 received 0 m3) must be 'Deferred', NOT 'Allocated'!
    ext_a = client.get("/api/demands/EXT-A01").json()
    assert ext_a["allocated"] == 0.0
    assert ext_a["status"] == "Deferred"

    # Partial order (EXT-B01 received 500/700 m3) must be 'Partial'!
    ext_b = client.get("/api/demands/EXT-B01").json()
    assert ext_b["allocated"] == 500.0
    assert ext_b["status"] == "Partial"

    # Full order (INT-X01 received 900/900 m3) must be 'Allocated'
    int_x = client.get("/api/demands/INT-X01").json()
    assert int_x["allocated"] == 900.0
    assert int_x["status"] == "Allocated"

    # Audit trail must contain Accept entries
    audits = client.get("/api/audit?plant=Plant%2002&action_type=Accept").json()
    assert len(audits) >= 4


def test_override_rule5_rule6_and_cross_functional_review_revert(client):
    """Rule 5 mandatory reason -> Rule 6 extreme trade-off -> Committee Revert restores recommendation."""
    client.post("/api/allocation/run?plant=Plant%2002&product=AAC%20Block")

    # Rule 5: blank reason rejected
    bad = client.post(
        "/api/allocation/override",
        json={"demand_id": "INT-X01", "actual": 200, "reason": "   ", "plant": "Plant 02"},
    )
    assert bad.status_code == 400

    # Negative quantity rejected by Pydantic
    neg = client.post(
        "/api/allocation/override",
        json={"demand_id": "INT-X01", "actual": -10, "reason": "Test", "plant": "Plant 02"},
    )
    assert neg.status_code == 422

    # Valid override slashing Project X from 900 -> 200 triggers Rule 6 (>RM100k delta)
    ok = client.post(
        "/api/allocation/override",
        json={
            "demand_id": "INT-X01",
            "actual": 200,
            "reason": "Customer contractual commitment",
            "plant": "Plant 02",
        },
    )
    assert ok.status_code == 200
    body = ok.json()
    assert body["review_required"] is True
    assert body["review_status"] == "Pending"
    assert body["new_status"] == "Partial"
    audit_id = body["audit_id"]

    # Rule 6 exception must appear in Exception Center with typed value_unit == 'RM'
    excs = client.get("/api/exceptions?plant=Plant%2002").json()
    r6 = [e for e in excs if e.get("audit_id") == audit_id]
    assert len(r6) == 1
    assert r6[0]["value_unit"] == "RM"

    # RBAC check: Plant Scheduler cannot resolve Rule 6 Cross-Functional Review!
    sched_tok = client.post("/api/auth/demo-role", json={"role": "plant_scheduler"}).json()["access_token"]
    denied = client.post(
        f"/api/allocation/review/{audit_id}",
        json={"decision": "Reverted", "notes": "Not authorised"},
        headers={"Authorization": f"Bearer {sched_tok}"},
    )
    assert denied.status_code == 403

    # Cross-Functional Review Committee CAN resolve and Revert!
    comm_tok = client.post("/api/auth/demo-role", json={"role": "review_committee"}).json()["access_token"]
    resolved = client.post(
        f"/api/allocation/review/{audit_id}",
        json={"decision": "Reverted", "notes": "Protect Tower A critical pour schedule"},
        headers={"Authorization": f"Bearer {comm_tok}"},
    )
    assert resolved.status_code == 200
    assert resolved.json()["review_status"] == "Reverted"

    # Project X must be restored to 900 m3, and Rule 6 alert disappears from active Exception Center!
    assert client.get("/api/demands/INT-X01").json()["allocated"] == 900.0
    excs_after = client.get("/api/exceptions?plant=Plant%2002").json()
    assert not any(e.get("audit_id") == audit_id for e in excs_after)


def test_scenario_presets_guard_and_persisted_delta(client):
    presets = client.get("/api/scenario/presets?plant=Plant%2002&product=AAC%20Block").json()
    assert len(presets["presets"]) == 3
    opt = presets["presets"][0]
    margin_only = presets["presets"][1]
    assert opt["total_value"] > margin_only["total_value"]
    assert margin_only["delta"]["total_value"] < 0

    # Over-capacity guard
    over = client.post(
        "/api/scenario/run",
        json={
            "name": "Over Cap",
            "plant": "Plant 02",
            "product": "AAC Block",
            "allocations": {"INT-X01": 900, "INT-Y01": 600, "EXT-A01": 800, "EXT-B01": 700},
        },
    )
    assert over.status_code == 400

    # Valid Margin-Only run persists actual vs_recommendation delta (fixing v1.0 hardcoded 0 bug!)
    run = client.post(
        "/api/scenario/run",
        json={
            "name": "Margin First Test",
            "plant": "Plant 02",
            "product": "AAC Block",
            "allocations": {"EXT-B01": 700, "EXT-A01": 800, "INT-X01": 500},
        },
    )
    assert run.status_code == 200
    hist = client.get("/api/scenario/history?plant=Plant%2002").json()
    assert hist[0]["name"] == "Margin First Test"
    assert hist[0]["vs_recommendation"] == run.json()["delta"]["total_value"]
    assert hist[0]["vs_recommendation"] < 0


def test_full_reset_restores_capacities_rules_and_demands(client):
    """Reset must restore capacities & rules too (fixing v1.0 incomplete reset bug!)."""
    client.put("/api/rules/w_margin", json={"value": 0.55})
    caps = client.get("/api/capacity?plant=Plant%2002&product=AAC%20Block").json()
    wk0 = caps[0]["production_date"]
    client.put(f"/api/capacity/Plant%2002/AAC%20Block/{wk0}", json={"theoretical": 9999})
    assert client.get("/api/capacity?plant=Plant%2002&product=AAC%20Block").json()[0]["theoretical"] == 9999

    assert client.post("/api/reset").status_code == 200
    assert client.get("/api/capacity?plant=Plant%2002&product=AAC%20Block").json()[0]["theoretical"] == 2550
    rules = {r["key"]: r["value"] for r in client.get("/api/rules").json()}
    assert rules["w_margin"] == 0.35
