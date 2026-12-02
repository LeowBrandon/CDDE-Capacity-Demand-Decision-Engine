"""Seed data and database initialization for CDDE MVP v2.0.

Includes:
- 2 active plants (Plant 02 Klang, Plant 05 Penang)
- 4 building-materials product lines (AAC Block, AAC Panel, Ready-Mix, Precast Beam)
  with full multi-product capacity buckets across a rolling 12-week horizon
- The proposal's exact worked constrained-capacity scenario (Project X RM161k,
  Project Y RM40k, External A RM120/m3, External B RM140/m3)
- 8 weeks of historical actual vs forecast demand per plant/product for the
  Demand Forecasting & Anomaly Detection module (Proposal Section 44)
- 4 demo governance accounts matching Proposal Section 7 roles
"""

from __future__ import annotations

import hashlib
import sqlite3
from datetime import datetime, timedelta

from cdde import config
from cdde.db import get_db, init_schema, invalidate_rules_cache

DEFAULT_RULES = [
    ("w_margin", 0.35, "scoring", "weight", "Priority score weight: contribution margin"),
    ("w_urgency", 0.20, "scoring", "weight", "Priority score weight: delivery urgency"),
    ("w_programme", 0.30, "scoring", "weight", "Priority score weight: programme impact"),
    ("w_contractual", 0.15, "scoring", "weight", "Priority score weight: contractual commitment"),
    ("margin_scale_rm", 200.0, "scoring", "RM/m3", "Reference margin for 100-pt score normalisation (fixes v1.0 RM100 cap distortion)"),
    ("programme_scale_rm", 200000.0, "scoring", "RM", "Reference programme exposure for 100-pt score normalisation"),
    ("cw_firm", 1.0, "confidence", "ratio", "Planning & expected-value weight: Firm demand"),
    ("cw_probable", 0.7, "confidence", "ratio", "Planning & expected-value weight: Probable demand"),
    ("cw_forecast", 0.3, "confidence", "ratio", "Planning & expected-value weight: Forecast demand"),
    ("critical_programme_threshold", 100000.0, "governance", "RM", "Rule 3: programme exposure >= threshold AND shortfall > 0 => RED exception"),
    ("forecast_capacity_cap_pct", 20.0, "constraints", "%", "Rule 4: Forecast demand capped at this % of available capacity in optimiser"),
    ("extreme_tradeoff_threshold", 100000.0, "governance", "RM", "Rule 6: override economic delta >= threshold => Cross-Functional Review"),
    ("amber_utilisation", 90.0, "alerts", "%", "Capacity utilisation >= threshold without shortage => AMBER watch"),
    ("forecast_spike_pct", 25.0, "forecasting", "%", "Abnormal demand jump above baseline forecast => AMBER spike alert"),
    ("inventory_carrying_rate_pct", 12.0, "kpis", "%/yr", "Annual finished-goods inventory carrying cost rate (Proposal Sec 10.1)"),
    ("avg_production_cost_rm", 180.0, "kpis", "RM/m3", "Average production cost per m3 for inventory valuation"),
    ("avg_delay_cost_per_day_rm", 20000.0, "kpis", "RM/day", "Average avoidable programme delay exposure per day (Proposal Sec 10.3)"),
]

PLANTS = [
    ("Plant 02", "Klang Valley", "Active"),
    ("Plant 05", "Penang North", "Active"),
]

PRODUCTS = [
    ("AAC Block", "AAC", "m3", 50.0, 2.0),
    ("AAC Panel", "AAC", "m3", 40.0, 3.5),
    ("Ready-Mix", "Concrete", "m3", 60.0, 1.5),
    ("Precast Beam", "Precast", "m3", 30.0, 4.0),
]

PLANT_PRODUCTS = {
    "Plant 02": ["AAC Block", "AAC Panel"],
    "Plant 05": ["Ready-Mix", "Precast Beam"],
}

PROJECTS = [
    ("Project X", "Plant 02", "Tower A Podium Core Walls", 23000.0, "Critical", "Commercial Rep"),
    ("Project Y", "Plant 02", "Block B Level 12 Partition", 20000.0, "High", "Commercial Rep"),
    ("Project Z", "Plant 02", "Retail Wing Phase 2", 12000.0, "Standard", "Commercial Rep"),
    ("Tower C Facade", "Plant 02", "External Cladding Panels", 18000.0, "High", "Commercial Rep"),
    ("Project P", "Plant 05", "Penang Pier Deck Pour", 18000.0, "Critical", "Commercial Rep"),
    ("Project Q", "Plant 05", "Access Ramp Foundation", 15000.0, "Standard", "Commercial Rep"),
    ("Viaduct Span 4", "Plant 05", "Precast Girder Erection", 22000.0, "Critical", "Commercial Rep"),
]

CUSTOMERS = [
    ("ABC Contractor", 80.0, 0.0, "Key"),
    ("BuildMax", 85.0, 0.0, "Strategic"),
    ("MegaBuild", 65.0, 0.0, "Standard"),
    ("UrbanWorks", 60.0, 0.0, "Standard"),
    ("Skyline Dev", 75.0, 0.0, "Key"),
    ("Apex Interiors", 72.0, 0.0, "Key"),
    ("Harbour City", 85.0, 0.0, "Strategic"),
    ("MetroBuild", 70.0, 0.0, "Standard"),
    ("Coastline", 60.0, 0.0, "Standard"),
    ("Northern Infra", 82.0, 0.0, "Strategic"),
]


def _hash_password(password: str) -> str:
    salt = "cdde-v2-static-demo-salt"
    dk = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt.encode("utf-8"), 60_000)
    return f"pbkdf2_sha256$60000${salt}${dk.hex()}"


SEED_USERS = [
    ("supervisor", "Plant Supervisor (Klang)", "plant_supervisor", _hash_password("cdde2026")),
    ("scheduler", "Plant Scheduler", "plant_scheduler", _hash_password("cdde2026")),
    ("commercial", "Project / Commercial Rep", "commercial_rep", _hash_password("cdde2026")),
    ("committee", "Cross-Functional Review Chair", "review_committee", _hash_password("cdde2026")),
]

SEED_KPIS = [
    ("Excess inventory", 1500.0, 1320.0, "m3", "down", "5-10% reduction in excess inventory", 21.6),
    ("Lost contribution", 72000.0, 51000.0, "RM/mo", "down", "5-15% reduction in preventable lost margin", 12.0),
    ("Avoidable programme days", 5.0, 3.0, "days/mo", "down", "20% reduction during pilot", 240000.0),
    ("Forecast error", 22.0, 15.0, "%", "down", "10-20% improvement vs baseline", 0.0),
    ("Allocation escalations", 18.0, 7.0, "cases/mo", "down", "Routine decisions resolved locally", 0.0),
]


def _seed_demands_rows(base_date):
    def dstr(offset: int) -> str:
        return (base_date + timedelta(days=offset)).isoformat()

    # Tuple format:
    # (demand_id, demand_type, customer, project, plant, product, qty, min_commit, min_batch,
    #  req_off, latest_off, margin, prod_cost, op_penalty, prog_days, prog_cost, prog_mode,
    #  crit_pct, contractual, urgency, confidence, source_type)
    raw = [
        # --- Plant 02 · AAC Block (Week 1 constrained capacity = 2,000 m3; Proposal worked example) ---
        ("EXT-A01", "External", "ABC Contractor", "", "Plant 02", "AAC Block", 800, 0, 50, 1, 3, 120, 180, 0, 0, 0, "proportional", 90, 80, 90, "Firm", "Sales Order"),
        ("EXT-B01", "External", "BuildMax", "", "Plant 02", "AAC Block", 700, 0, 50, 1, 2, 140, 180, 0, 0, 0, "proportional", 90, 85, 95, "Firm", "Sales Order"),
        ("INT-X01", "Internal", "", "Project X", "Plant 02", "AAC Block", 900, 0, 100, 1, 3, 90, 180, 0, 7, 23000, "proportional", 90, 90, 100, "Firm", "Project Schedule"),
        ("INT-Y01", "Internal", "", "Project Y", "Plant 02", "AAC Block", 600, 0, 50, 2, 8, 105, 180, 0, 2, 20000, "proportional", 90, 70, 85, "Firm", "Project Schedule"),
        ("EXT-C01", "External", "MegaBuild", "", "Plant 02", "AAC Block", 300, 0, 50, 3, 9, 130, 180, 0, 0, 0, "proportional", 90, 65, 70, "Probable", "WhatsApp"),
        ("INT-Z01", "Internal", "", "Project Z", "Plant 02", "AAC Block", 500, 0, 50, 5, 11, 95, 180, 0, 3, 12000, "proportional", 90, 75, 70, "Forecast", "Project Pipeline"),
        # Week 2 & 3 Plant 02 AAC Block (gives realistic rolling 12-week pressure)
        ("EXT-D01", "External", "UrbanWorks", "", "Plant 02", "AAC Block", 1450, 0, 50, 8, 11, 125, 180, 0, 0, 0, "proportional", 90, 60, 65, "Firm", "Sales Order"),
        ("INT-X02", "Internal", "", "Project X", "Plant 02", "AAC Block", 1800, 0, 100, 9, 11, 92, 180, 0, 5, 23000, "proportional", 90, 90, 92, "Firm", "Project Schedule"),
        ("EXT-E01", "External", "Skyline Dev", "", "Plant 02", "AAC Block", 1900, 0, 50, 10, 13, 128, 180, 0, 0, 0, "proportional", 90, 75, 68, "Probable", "Quotation"),
        ("EXT-E02", "External", "BuildMax", "", "Plant 02", "AAC Block", 1600, 0, 50, 15, 18, 138, 180, 0, 0, 0, "proportional", 90, 85, 72, "Firm", "Sales Order"),
        ("INT-Y02", "Internal", "", "Project Y", "Plant 02", "AAC Block", 1400, 0, 50, 16, 20, 105, 180, 0, 3, 20000, "proportional", 90, 70, 75, "Probable", "Project Schedule"),
        ("EXT-E03", "External", "ABC Contractor", "", "Plant 02", "AAC Block", 1800, 0, 50, 22, 26, 122, 180, 0, 0, 0, "proportional", 90, 78, 60, "Forecast", "Sales Forecast"),
        # --- Plant 02 · AAC Panel (Multi-product line!) ---
        ("INT-C01", "Internal", "", "Tower C Facade", "Plant 02", "AAC Panel", 750, 0, 50, 2, 4, 155, 210, 2, 4, 18000, "threshold", 95, 88, 92, "Firm", "Project Schedule"),
        ("EXT-P01", "External", "Apex Interiors", "", "Plant 02", "AAC Panel", 680, 150, 40, 2, 5, 185, 210, 1, 0, 0, "proportional", 90, 72, 80, "Firm", "Sales Order"),
        ("EXT-P02", "External", "Skyline Dev", "", "Plant 02", "AAC Panel", 420, 0, 40, 4, 10, 178, 210, 1, 0, 0, "proportional", 90, 75, 65, "Probable", "Quotation"),
        # --- Plant 05 · Ready-Mix ---
        ("EXT-F01", "External", "Harbour City", "", "Plant 05", "Ready-Mix", 1200, 0, 60, 1, 2, 68, 135, 0, 0, 0, "proportional", 90, 85, 80, "Firm", "Sales Order"),
        ("INT-P01", "Internal", "", "Project P", "Plant 05", "Ready-Mix", 800, 0, 60, 2, 4, 55, 135, 0, 4, 18000, "proportional", 90, 80, 90, "Firm", "Project Schedule"),
        ("EXT-G01", "External", "MetroBuild", "", "Plant 05", "Ready-Mix", 950, 0, 60, 2, 4, 72, 135, 0, 0, 0, "proportional", 90, 70, 75, "Probable", "WhatsApp"),
        ("INT-Q01", "Internal", "", "Project Q", "Plant 05", "Ready-Mix", 400, 0, 60, 5, 8, 60, 135, 0, 2, 15000, "proportional", 90, 65, 70, "Probable", "Project Pipeline"),
        ("EXT-H01", "External", "Coastline", "", "Plant 05", "Ready-Mix", 1500, 0, 60, 9, 12, 70, 135, 0, 0, 0, "proportional", 90, 60, 60, "Forecast", "Sales Forecast"),
        # --- Plant 05 · Precast Beam ---
        ("INT-V01", "Internal", "", "Viaduct Span 4", "Plant 05", "Precast Beam", 450, 0, 30, 2, 4, 160, 260, 3, 6, 22000, "threshold", 95, 92, 95, "Firm", "Project Schedule"),
        ("EXT-N01", "External", "Northern Infra", "", "Plant 05", "Precast Beam", 480, 100, 30, 3, 5, 195, 260, 2, 0, 0, "proportional", 90, 82, 85, "Firm", "Sales Order"),
    ]
    now = datetime.now().isoformat()
    return [
        (
            did, dtype, cust, proj, plant, prod, qty, min_c, min_b,
            dstr(req), dstr(late), margin, pcost_u, op_pen, pdays, pcost, pmode,
            crit_pct, cp, urg, conf, src, now, now,
        )
        for (
            did, dtype, cust, proj, plant, prod, qty, min_c, min_b,
            req, late, margin, pcost_u, op_pen, pdays, pcost, pmode,
            crit_pct, cp, urg, conf, src,
        ) in raw
    ]


def _seed_capacities_rows(base_date):
    rows = []
    # Week 0 for Plant 02 / AAC Block: 2,550 - 300 - 200 - 50 - 0 + 0 = 2,000 m3 exact!
    # Matches the exact 2,000 m3 worked example in the Proposal (Sections 6, 30, 51)!
    configs = {
        ("Plant 02", "AAC Block"):    (2550, 300, 200, 50, 0, 5050, 200, 100, 50, 150),
        ("Plant 02", "AAC Panel"):    (1550, 150, 100, 50, 50, 2200, 120, 80, 50, 60),
        ("Plant 05", "Ready-Mix"):    (2700, 300, 200, 100, 0, 5100, 200, 100, 100, 0),
        ("Plant 05", "Precast Beam"): (900, 100, 50, 50, 0, 1300, 80, 50, 50, 40),
    }
    for (plant, prod), (t0, m0, d0, c0, s0, tw, mw, dw, cw, sw) in configs.items():
        for w in range(12):
            dt = (base_date + timedelta(days=7 * w)).isoformat()
            if w == 0:
                rows.append((plant, prod, dt, t0, m0, d0, c0, 0, s0))
            else:
                # Slight realistic maintenance bump in week 4
                maint = mw + (200 if w == 3 else 0)
                rows.append((plant, prod, dt, tw, maint, dw, cw, 0, sw if w == 1 else 0))
    return rows


def _seed_historical_rows(base_date):
    """Seed 8 weeks of realistic historical actual vs forecast demand per plant/product."""
    profiles = {
        ("Plant 02", "AAC Block"):    [(3100, 3300, 0.96), (3450, 3400, 1.00), (3620, 3550, 1.03), (3890, 3600, 1.06), (3510, 3700, 1.01), (3740, 3680, 1.04), (4120, 3850, 1.08), (3980, 4050, 1.05)],
        ("Plant 02", "AAC Panel"):    [(1180, 1250, 0.95), (1260, 1280, 0.99), (1320, 1300, 1.02), (1410, 1350, 1.05), (1290, 1340, 1.00), (1380, 1360, 1.03), (1490, 1420, 1.07), (1450, 1480, 1.04)],
        ("Plant 05", "Ready-Mix"):    [(2850, 3000, 0.97), (3120, 3100, 1.01), (3280, 3200, 1.04), (3400, 3320, 1.05), (3050, 3250, 0.99), (3310, 3280, 1.02), (3520, 3410, 1.06), (3480, 3500, 1.03)],
        ("Plant 05", "Precast Beam"): [(680, 720, 0.96), (740, 730, 1.00), (790, 760, 1.04), (820, 790, 1.06), (760, 800, 1.01), (810, 790, 1.03), (860, 830, 1.07), (840, 850, 1.04)],
    }
    rows = []
    for (plant, prod), series in profiles.items():
        for idx, (actual, fcst, seas) in enumerate(series):
            wk = (base_date - timedelta(days=7 * (len(series) - idx))).isoformat()
            rows.append((plant, prod, wk, actual, fcst, seas))
    return rows


def seed_all(conn: sqlite3.Connection, force_reset: bool = False) -> None:
    """Populate reference tables and seed demo data idempotently (or reset cleanly)."""
    base_date = config.current_week_start()
    init_schema(conn)

    if force_reset:
        for tbl in (
            "allocations", "audits", "scenarios", "ai_intake",
            "demands", "capacities", "historical_demand", "rules", "kpis",
            "projects", "customers",
        ):
            conn.execute(f"DELETE FROM {tbl}")

    for k, v, cat, unit, desc in DEFAULT_RULES:
        conn.execute(
            "INSERT OR IGNORE INTO rules(key, value, category, unit, description) VALUES(?,?,?,?,?)",
            (k, v, cat, unit, desc),
        )

    if conn.execute("SELECT COUNT(*) FROM plants").fetchone()[0] == 0:
        conn.executemany("INSERT INTO plants(name, location, status) VALUES(?,?,?)", PLANTS)
    if conn.execute("SELECT COUNT(*) FROM products").fetchone()[0] == 0:
        conn.executemany(
            "INSERT INTO products(name, product_type, unit, default_min_batch, default_changeover_penalty) VALUES(?,?,?,?,?)",
            PRODUCTS,
        )
    if conn.execute("SELECT COUNT(*) FROM projects").fetchone()[0] == 0:
        for pname, plant, ms, cost, crit, val in PROJECTS:
            deadline = (base_date + timedelta(days=14)).isoformat()
            conn.execute(
                "INSERT INTO projects(project_name, plant, milestone, deadline, delay_cost_per_day, criticality, validated_by) VALUES(?,?,?,?,?,?,?)",
                (pname, plant, ms, deadline, cost, crit, val),
            )
    if conn.execute("SELECT COUNT(*) FROM customers").fetchone()[0] == 0:
        conn.executemany(
            "INSERT INTO customers(customer_name, contract_priority, min_commitment_pct, tier) VALUES(?,?,?,?)",
            CUSTOMERS,
        )
    if conn.execute("SELECT COUNT(*) FROM users").fetchone()[0] == 0:
        conn.executemany(
            "INSERT INTO users(username, display_name, role, password_hash) VALUES(?,?,?,?)",
            SEED_USERS,
        )
    if conn.execute("SELECT COUNT(*) FROM demands").fetchone()[0] == 0:
        conn.executemany(
            """INSERT INTO demands(
                demand_id, demand_type, customer_name, project_name, plant, product,
                quantity, min_commitment, min_batch_size, required_date, latest_date,
                margin_per_unit, production_cost, operational_penalty,
                programme_days, programme_cost_per_day, programme_mode,
                critical_fulfilment_pct, contractual_priority, urgency_score,
                confidence, source_type, created_at, updated_at
            ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            _seed_demands_rows(base_date),
        )
    if conn.execute("SELECT COUNT(*) FROM capacities").fetchone()[0] == 0:
        conn.executemany(
            """INSERT INTO capacities(
                plant, product, production_date, theoretical, maintenance,
                downtime, changeover, committed, stock_on_hand
            ) VALUES(?,?,?,?,?,?,?,?,?)""",
            _seed_capacities_rows(base_date),
        )
    if conn.execute("SELECT COUNT(*) FROM historical_demand").fetchone()[0] == 0:
        conn.executemany(
            """INSERT INTO historical_demand(
                plant, product, week_start, actual_qty, forecast_qty, seasonality_idx
            ) VALUES(?,?,?,?,?,?)""",
            _seed_historical_rows(base_date),
        )
    if conn.execute("SELECT COUNT(*) FROM kpis").fetchone()[0] == 0:
        conn.executemany(
            "INSERT INTO kpis(name, before_val, pilot_val, unit, direction, target_desc, rm_per_unit_factor) VALUES(?,?,?,?,?,?,?)",
            SEED_KPIS,
        )

    conn.commit()
    invalidate_rules_cache()


def bootstrap_database(db_path: str | None = None) -> None:
    with get_db(db_path) as conn:
        seed_all(conn, force_reset=False)
