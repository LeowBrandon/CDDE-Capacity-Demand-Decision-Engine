"""Tests for Demand Forecasting (Proposal Sec 44) and live KPI Economic Value calculation."""

from __future__ import annotations


def test_forecast_module_produces_12_weeks_ci_and_accuracy(client):
    r = client.get("/api/forecast?plant=Plant%2002&product=AAC%20Block")
    assert r.status_code == 200
    fc = r.json()
    assert len(fc["history"]) == 8
    assert len(fc["projections"]) == 12
    assert fc["accuracy"]["wape_pct"] > 0
    for p in fc["projections"]:
        assert p["ci95_low"] <= p["ci80_low"] <= p["forecast"] <= p["ci80_high"] <= p["ci95_high"]


def test_kpi_economic_value_and_live_edit(client):
    r = client.get("/api/kpis")
    assert r.status_code == 200
    data = r.json()
    ev = data["economic_value"]
    # Seed KPIs: inventory 180m3*180*12% = RM3,888 + margin 21k*12 = RM252,000 + delay 2d*20k*12 = RM480,000 = RM735,888
    assert ev["inventory_annual_rm"] > 0
    assert ev["margin_annual_rm"] == 252000.0
    assert ev["programme_annual_rm"] == 480000.0
    assert ev["total_annual_rm"] == round(ev["inventory_annual_rm"] + 252000.0 + 480000.0, 2)

    # Edit first KPI (Excess inventory) and verify economic value updates live
    kpi_id = data["kpis"][0]["id"]
    upd = client.put(f"/api/kpis/{kpi_id}", json={"pilot_val": 1000})
    assert upd.status_code == 200
    assert upd.json()["economic_value"]["inventory_annual_rm"] > ev["inventory_annual_rm"]
