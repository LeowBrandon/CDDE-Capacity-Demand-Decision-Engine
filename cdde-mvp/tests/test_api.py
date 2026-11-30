"""API tests for the CDDE MVP. Run: pytest tests/ -v  (from the cdde-mvp folder)"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from fastapi.testclient import TestClient
import app as app_module

app_module.DB = os.path.join(os.path.dirname(os.path.abspath(__file__)), "test_cdde.db")
if os.path.exists(app_module.DB):
    os.remove(app_module.DB)
app_module.init_db()

client = TestClient(app_module.app)


def test_meta():
    r = client.get("/api/meta")
    assert r.status_code == 200
    body = r.json()
    assert "Plant 02" in body["plants"]
    assert body["confidence_weights"]["Probable"] == 0.7


def test_dashboard_rule2_and_project_x_priority():
    """Constrained week: optimiser must protect Project X's RM161k programme exposure."""
    r = client.get("/api/dashboard/today?plant=Plant 02")
    assert r.status_code == 200
    d = r.json()
    assert d["rule"].startswith("Rule 2")
    assert d["shortage"] > 0
    rec = {a["demand_id"]: a for a in d["recommendation"]["allocations"]}
    assert rec["INT-X01"]["recommended"] == 900
    assert rec["INT-X01"]["programme_protected"] == 161000
    total = d["recommendation"]["contribution"] + d["recommendation"]["programme"]
    assert total == d["recommendation"]["total_value"]


def test_allocation_run_persists_recommendation():
    r = client.post("/api/allocation/run?plant=Plant 05")
    assert r.status_code == 200
    rec = client.get("/api/allocation/recommendation?plant=Plant 05")
    assert rec.status_code == 200
    assert len(rec.json()["allocations"]) > 0


def test_override_requires_reason():
    client.post("/api/allocation/run?plant=Plant 02")
    r = client.post("/api/allocation/override?plant=Plant 02",
                    json={"demand_id": "INT-X01", "actual": 500, "reason": ""})
    assert r.status_code == 400  # Rule 5


def test_override_triggers_rule6_review():
    client.post("/api/allocation/run?plant=Plant 02")
    r = client.post("/api/allocation/override?plant=Plant 02",
                    json={"demand_id": "INT-X01", "actual": 200,
                          "reason": "Customer contractual commitment"})
    assert r.status_code == 200
    body = r.json()
    assert body["review_required"] is True  # value impact > RM100k threshold
    audit = client.get("/api/audit?plant=Plant 02").json()
    assert any(a["review_flag"] == 1 for a in audit)


def test_scenario_capacity_guard_and_delta():
    client.post("/api/allocation/run?plant=Plant 02")
    over = client.post("/api/scenario/run", json={
        "plant": "Plant 02",
        "allocations": {"INT-X01": 900, "INT-Y01": 600, "EXT-A01": 800, "EXT-B01": 700}})
    assert over.status_code == 400  # exceeds available capacity
    ok = client.post("/api/scenario/run", json={
        "plant": "Plant 02",
        "allocations": {"INT-X01": 900, "EXT-B01": 700, "EXT-A01": 350}})
    assert ok.status_code == 200
    body = ok.json()
    assert "delta" in body and "recommendation" in body
    # Displacing Project X must reduce total protected value
    assert body["delta"]["total_value"] < 0


def test_exceptions_include_rule3():
    es = client.get("/api/exceptions?plant=Plant 02").json()
    assert any(e["rule"].startswith("Rule 3") for e in es)


def test_12week_view():
    r = client.get("/api/dashboard/12-week?plant=Plant 02")
    assert r.status_code == 200
    weeks = r.json()["weeks"]
    assert len(weeks) == 12
    assert weeks[0]["risk"] == "RED"


def test_demand_crud():
    payload = {"demand_type": "External", "customer_name": "PyTest Co",
               "plant": "Plant 02", "product": "AAC Block", "quantity": 100,
               "required_date": app_module.DEMO_TODAY.isoformat(),
               "margin_per_unit": 110, "confidence": "Firm"}
    r = client.post("/api/demands", json=payload)
    assert r.status_code == 200
    did = r.json()["demand_id"]
    payload["quantity"] = 150
    assert client.put(f"/api/demands/{did}", json=payload).status_code == 200
    ds = client.get("/api/demands?plant=Plant 02").json()
    assert any(d["demand_id"] == did and d["quantity"] == 150 for d in ds)


def test_import_preview_and_commit():
    import io
    csv = ("Demand ID,Type,Customer,Plant,Product,Qty,Required Date,Margin,Status\n"
           f"T-1,External,Co A,Plant 02,AAC Block,200,{app_module.DEMO_TODAY.isoformat()},120,Firm\n"
           "T-2,External,Co B,Plant 02,AAC Block,0,not-a-date,90,Firm\n")
    r = client.post("/api/import/preview",
                    files={"file": ("demands.csv", io.BytesIO(csv.encode()), "text/csv")})
    assert r.status_code == 200
    body = r.json()
    assert body["total"] == 2 and body["valid"] == 1 and body["invalid"] == 1
    r2 = client.post("/api/import/commit", json={"rows": body["rows"]})
    assert r2.status_code == 200
    assert r2.json()["imported"] == 1


def test_ai_extract_and_review_workflow():
    r = client.post("/api/ai/extract",
                    json={"text": "Need another 450 cubes for Block C by Friday. Site is now pushing the programme."})
    assert r.status_code == 200
    body = r.json()
    assert body["extracted"]["quantity"] == 450
    assert body["extracted"]["project"] == "Block C"
    assert body["status"] == "Pending Review"
    rid = body["id"]
    bad = client.post(f"/api/ai/intake/{rid}/review",
                      json={"action": "approve", "edits": {"quantity": 0}})
    assert bad.status_code == 400  # quantity required
    ok = client.post(f"/api/ai/intake/{rid}/review",
                     json={"action": "approve", "user": "tester"})
    assert ok.status_code == 200
    assert ok.json()["status"] == "Approved"


def test_rules_configurable():
    r = client.get("/api/rules")
    keys = {x["key"] for x in r.json()}
    assert "w_margin" in keys and "extreme_tradeoff_threshold" in keys
    assert client.put("/api/rules/w_margin", json={"value": 0.4}).status_code == 200
    val = [x for x in client.get("/api/rules").json() if x["key"] == "w_margin"][0]["value"]
    assert val == 0.4


def test_reset():
    r = client.post("/api/reset")
    assert r.status_code == 200
    ds = client.get("/api/demands").json()
    assert len(ds) == len(app_module.SEED_DEMANDS)
