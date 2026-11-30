"""
CDDE - Capacity & Demand Decision Engine (MVP v1.0)
====================================================
Implements the proposal "Capacity Allocation & Integrated Demand Planning":
one demand pool -> one capacity view -> one transparent economic scoring
model -> local decision ownership -> measurable business outcomes.

Stack: FastAPI + SQLite + SciPy MILP optimiser + rule-based AI extraction.
AI assists data capture only; allocation decisions stay rule-based and
human-controlled (proposal design principle #53).
"""
from fastapi import FastAPI, HTTPException, UploadFile, File
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field
import sqlite3, os, json, re, io
from datetime import date, datetime, timedelta
import numpy as np
from scipy.optimize import milp, Bounds, LinearConstraint

BASE = os.path.dirname(__file__)
DB = os.path.join(BASE, "data", "cdde.db")
app = FastAPI(title="CDDE - Capacity & Demand Decision Engine", version="1.0.0")

# ---------------------------------------------------------------- DB layer

SCHEMA = """
CREATE TABLE IF NOT EXISTS plants (
  id INTEGER PRIMARY KEY,
  name TEXT UNIQUE NOT NULL,
  location TEXT DEFAULT '',
  status TEXT DEFAULT 'Active'
);
CREATE TABLE IF NOT EXISTS products (
  id INTEGER PRIMARY KEY,
  name TEXT UNIQUE NOT NULL,
  product_type TEXT DEFAULT '',
  unit TEXT DEFAULT 'm3'
);
CREATE TABLE IF NOT EXISTS demands (
  id INTEGER PRIMARY KEY,
  demand_id TEXT UNIQUE NOT NULL,
  demand_type TEXT NOT NULL CHECK(demand_type IN ('Internal','External')),
  customer_name TEXT DEFAULT '',
  project_name TEXT DEFAULT '',
  plant TEXT NOT NULL,
  product TEXT NOT NULL,
  quantity REAL NOT NULL,
  allocated REAL DEFAULT 0,
  required_date TEXT NOT NULL,
  latest_date TEXT,
  margin_per_unit REAL DEFAULT 0,
  production_cost REAL DEFAULT 0,
  programme_days REAL DEFAULT 0,
  programme_cost_per_day REAL DEFAULT 0,
  contractual_priority REAL DEFAULT 50,
  urgency_score REAL DEFAULT 50,
  confidence TEXT DEFAULT 'Firm' CHECK(confidence IN ('Firm','Probable','Forecast')),
  status TEXT DEFAULT 'Open' CHECK(status IN ('Open','Allocated','Closed')),
  source_type TEXT DEFAULT 'Manual',
  source_reference TEXT DEFAULT '',
  created_at TEXT,
  updated_at TEXT
);
CREATE TABLE IF NOT EXISTS capacities (
  id INTEGER PRIMARY KEY,
  plant TEXT NOT NULL,
  product TEXT NOT NULL,
  production_date TEXT NOT NULL,
  theoretical REAL NOT NULL,
  maintenance REAL DEFAULT 0,
  downtime REAL DEFAULT 0,
  changeover REAL DEFAULT 0,
  committed REAL DEFAULT 0,
  UNIQUE(plant, product, production_date)
);
CREATE TABLE IF NOT EXISTS allocations (
  id INTEGER PRIMARY KEY,
  run_time TEXT,
  plant TEXT,
  production_date TEXT,
  demand_id TEXT,
  recommended REAL,
  score REAL,
  contribution REAL,
  programme_protected REAL,
  decision TEXT DEFAULT 'Recommended',
  decided_by TEXT DEFAULT '',
  reason TEXT DEFAULT ''
);
CREATE TABLE IF NOT EXISTS audits (
  id INTEGER PRIMARY KEY,
  timestamp TEXT,
  plant TEXT,
  demand_id TEXT,
  recommended REAL,
  actual REAL,
  delta_value REAL DEFAULT 0,
  reason TEXT,
  user TEXT DEFAULT 'demo-supervisor',
  review_flag INTEGER DEFAULT 0
);
CREATE TABLE IF NOT EXISTS ai_intake (
  id INTEGER PRIMARY KEY,
  timestamp TEXT,
  raw_text TEXT,
  extracted_json TEXT,
  confidence REAL,
  status TEXT DEFAULT 'Pending Review',
  reviewed_by TEXT DEFAULT '',
  demand_id TEXT DEFAULT ''
);
CREATE TABLE IF NOT EXISTS rules (
  key TEXT PRIMARY KEY,
  value REAL NOT NULL,
  description TEXT DEFAULT ''
);
CREATE TABLE IF NOT EXISTS kpis (
  id INTEGER PRIMARY KEY,
  name TEXT UNIQUE NOT NULL,
  before_val REAL,
  pilot_val REAL,
  unit TEXT DEFAULT '',
  direction TEXT DEFAULT 'down'
);
CREATE TABLE IF NOT EXISTS scenarios (
  id INTEGER PRIMARY KEY,
  run_time TEXT,
  plant TEXT,
  production_date TEXT,
  created_by TEXT DEFAULT 'demo-supervisor',
  allocations_json TEXT,
  contribution REAL,
  programme REAL,
  total_value REAL,
  vs_recommendation REAL DEFAULT 0
);
"""

DEFAULT_RULES = [
    ("w_margin",        0.35, "Priority score weight: contribution margin"),
    ("w_urgency",       0.20, "Priority score weight: delivery urgency"),
    ("w_programme",     0.30, "Priority score weight: programme impact"),
    ("w_contractual",   0.15, "Priority score weight: customer/contractual commitment"),
    ("cw_firm",         1.0,  "Planning weight: Firm demand"),
    ("cw_probable",     0.7,  "Planning weight: Probable demand"),
    ("cw_forecast",     0.3,  "Planning weight: Forecast demand"),
    ("critical_programme_threshold", 100000, "Rule 3: programme exposure above this + shortfall => RED exception (RM)"),
    ("forecast_capacity_cap_pct",    20,     "Rule 4: Forecast demand may not exceed this share of available capacity (%)"),
    ("extreme_tradeoff_threshold",   100000, "Rule 6: override value impact above this => cross-functional review (RM)"),
    ("amber_utilisation",            90,     "Utilisation above this % without shortage => AMBER watch"),
]

def week_start(d: date) -> date:
    return d - timedelta(days=d.weekday())

DEMO_TODAY = week_start(date.today())

PLANTS = [("Plant 02", "Klang"), ("Plant 05", "Penang")]
PRODUCTS = [("AAC Block", "AAC", "m3"), ("AAC Panel", "AAC", "m3"), ("Ready-Mix", "Concrete", "m3")]

# demand tuple: (demand_id, type, customer, project, plant, product, qty,
#                required(+days from DEMO_TODAY), latest(+days), margin,
#                prog_days, prog_cost/day, contractual, urgency, confidence, source)
SEED_DEMANDS = [
    ("EXT-A01","External","ABC Contractor","","Plant 02","AAC Block",800, 1, 2, 120, 0, 0,     80, 90,"Firm","Sales Order"),
    ("EXT-B01","External","BuildMax","","Plant 02","AAC Block",700, 1, 2, 140, 0, 0,     85, 95,"Firm","Sales Order"),
    ("INT-X01","Internal","","Project X","Plant 02","AAC Block",900, 1, 3, 90, 7, 23000, 90,100,"Firm","Project Schedule"),
    ("INT-Y01","Internal","","Project Y","Plant 02","AAC Block",600, 2, 4, 105, 2, 20000, 70, 85,"Firm","Project Schedule"),
    ("EXT-C01","External","MegaBuild","","Plant 02","AAC Block",300, 3, 5, 130, 0, 0,     65, 70,"Probable","WhatsApp"),
    ("INT-Z01","Internal","","Project Z","Plant 02","AAC Block",500, 6, 8, 95, 3, 12000, 75, 70,"Forecast","Project Pipeline"),
    ("EXT-D01","External","UrbanWorks","","Plant 02","AAC Block",450, 7, 9, 125, 0, 0,    60, 65,"Probable","Quotation"),
    ("EXT-E01","External","Skyline Dev","","Plant 02","AAC Block",650, 8, 10, 128, 0, 0,   75, 60,"Forecast","Sales Forecast"),
    ("EXT-F01","External","Harbour City","","Plant 05","Ready-Mix",1200, 1, 2, 68, 0, 0,    85, 80,"Firm","Sales Order"),
    ("INT-P01","Internal","","Project P","Plant 05","Ready-Mix",800, 2, 4, 55, 4, 18000, 80, 90,"Firm","Project Schedule"),
    ("EXT-G01","External","MetroBuild","","Plant 05","Ready-Mix",950, 2, 3, 72, 0, 0,     70, 75,"Probable","WhatsApp"),
    ("INT-Q01","Internal","","Project Q","Plant 05","Ready-Mix",400, 5, 7, 60, 2, 15000, 65, 70,"Probable","Project Pipeline"),
    ("EXT-H01","External","Coastline","","Plant 05","Ready-Mix",1500, 9, 12, 70, 0, 0,    60, 60,"Forecast","Sales Forecast"),
]

SEED_KPIS = [
    ("Excess inventory", 1500, 1320, "m3", "down"),
    ("Lost contribution", 72000, 51000, "RM", "down"),
    ("Avoidable programme days", 5, 3, "days", "down"),
    ("Forecast error", 22, 15, "%", "down"),
    ("Allocation escalations", 18, 7, "cases", "down"),
]


def conn():
    c = sqlite3.connect(DB)
    c.row_factory = sqlite3.Row
    return c


def dstr(offset_days: int) -> str:
    return (DEMO_TODAY + timedelta(days=offset_days)).isoformat()


def init_db():
    os.makedirs(os.path.dirname(DB), exist_ok=True)
    c = conn()
    c.executescript(SCHEMA)
    for k, v, desc in DEFAULT_RULES:
        c.execute("INSERT OR IGNORE INTO rules(key, value, description) VALUES(?,?,?)", (k, v, desc))
    if c.execute("SELECT COUNT(*) FROM plants").fetchone()[0] == 0:
        c.executemany("INSERT INTO plants(name, location) VALUES(?,?)", PLANTS)
        c.executemany("INSERT INTO products(name, product_type, unit) VALUES(?,?,?)", PRODUCTS)
    if c.execute("SELECT COUNT(*) FROM demands").fetchone()[0] == 0:
        for t in SEED_DEMANDS:
            (did, dtype, cust, proj, plant, prod, qty, req, late, margin,
             pdays, pcost, cp, urg, conf, src) = t
            c.execute("""INSERT INTO demands(demand_id,demand_type,customer_name,project_name,
                plant,product,quantity,required_date,latest_date,margin_per_unit,
                programme_days,programme_cost_per_day,contractual_priority,urgency_score,
                confidence,source_type,created_at,updated_at)
                VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (did, dtype, cust, proj, plant, prod, qty, dstr(req), dstr(late),
                 margin, pdays, pcost, cp, urg, conf, src,
                 datetime.now().isoformat(), datetime.now().isoformat()))
    if c.execute("SELECT COUNT(*) FROM capacities").fetchone()[0] == 0:
        for plant, _ in PLANTS:
            prods = ["AAC Block"] if plant == "Plant 02" else ["Ready-Mix"]
            for prod in prods:
                for w in range(12):
                    dt = (DEMO_TODAY + timedelta(days=7 * w)).isoformat()
                    theoretical = 2500 if w == 0 else 5000
                    maint = 300 if w == 0 else 200
                    down = 200 if w == 0 else 100
                    changeover = 100 if prod == "Ready-Mix" else 50
                    c.execute("""INSERT INTO capacities(plant,product,production_date,
                        theoretical,maintenance,downtime,changeover,committed)
                        VALUES(?,?,?,?,?,?,?,0)""",
                        (plant, prod, dt, theoretical, maint, down, changeover))
    if c.execute("SELECT COUNT(*) FROM kpis").fetchone()[0] == 0:
        c.executemany("INSERT INTO kpis(name, before_val, pilot_val, unit, direction) VALUES(?,?,?,?,?)",
                      SEED_KPIS)
    c.commit()
    c.close()


init_db()

# ------------------------------------------------------------- config/rules

def get_rule(c: sqlite3.Connection, key: str) -> float:
    r = c.execute("SELECT value FROM rules WHERE key=?", (key,)).fetchone()
    return float(r["value"]) if r else 0.0


def planning_weight(conf: str) -> float:
    c = conn()
    w = {"Firm": get_rule(c, "cw_firm"), "Probable": get_rule(c, "cw_probable"),
         "Forecast": get_rule(c, "cw_forecast")}.get(conf, 1.0)
    c.close()
    return w


# ------------------------------------------------------------- capacity model
# Theoretical - Maintenance - Downtime - Changeover - Committed = Available
# (proposal section 27)

def bucket_available(row) -> float:
    return max(0.0, row["theoretical"] - row["maintenance"] - row["downtime"]
               - row["changeover"] - row["committed"])


def capacity_rows(plant: str):
    c = conn()
    rows = c.execute("SELECT * FROM capacities WHERE plant=? ORDER BY product, production_date",
                     (plant,)).fetchall()
    c.close()
    return [{**dict(r), "available": round(bucket_available(r), 2)} for r in rows]


def capacity_buckets():
    c = conn()
    rows = c.execute("SELECT * FROM capacities ORDER BY plant, product, production_date").fetchall()
    c.close()
    return [{**dict(r), "available": round(bucket_available(r), 2)} for r in rows]


def bucket_for(plant: str, product: str, on_date: str):
    """Find the capacity bucket whose week contains on_date."""
    c = conn()
    rows = c.execute("""SELECT * FROM capacities WHERE plant=? AND product=?
                        ORDER BY production_date""", (plant, product)).fetchall()
    c.close()
    target = week_start(date.fromisoformat(on_date))
    for r in rows:
        if date.fromisoformat(r["production_date"]) >= target:
            return {**dict(r), "available": bucket_available(r)}
    return None


# ------------------------------------------------------------- scoring + engine
# Priority Score = w_margin*margin + w_urgency*urgency + w_programme*programme
#                  + w_contractual*contractual   (proposal section 4.1 / 29)

def priority_score(c: sqlite3.Connection, r) -> float:
    wm, wu, wp, wc = (get_rule(c, "w_margin"), get_rule(c, "w_urgency"),
                      get_rule(c, "w_programme"), get_rule(c, "w_contractual"))
    prog_total = r["programme_days"] * r["programme_cost_per_day"]
    # normalise each factor onto a 0-100 scale
    margin_pts = min(100.0, r["margin_per_unit"])          # RM/m3, cap at 100
    prog_pts = min(100.0, prog_total / 2000.0)             # RM exposure, cap at RM200k
    return round(wm * margin_pts + wu * r["urgency_score"] +
                 wp * prog_pts + wc * r["contractual_priority"], 1)


def value_per_unit(c: sqlite3.Connection, r) -> float:
    """Economic value per m3: contribution margin + avoided programme cost."""
    prog_per_unit = (r["programme_days"] * r["programme_cost_per_day"]) / max(r["quantity"], 1)
    return r["margin_per_unit"] + prog_per_unit * planning_weight_cached(c, r["confidence"])


def planning_weight_cached(c: sqlite3.Connection, conf: str) -> float:
    return {"Firm": get_rule(c, "cw_firm"), "Probable": get_rule(c, "cw_probable"),
            "Forecast": get_rule(c, "cw_forecast")}.get(conf, 1.0)


def allocate_bucket(plant: str, production_date: str):
    """Run the MILP allocation for one plant/product/week bucket (rules 1 & 2)."""
    c = conn()
    bucket = None
    for r in c.execute("SELECT * FROM capacities WHERE plant=? ORDER BY product, production_date",
                       (plant,)).fetchall():
        if r["production_date"] == production_date:
            bucket = r
            break
    if bucket is None:
        c.close()
        raise HTTPException(404, f"No capacity bucket for {plant} on {production_date}")
    product = bucket["product"]
    available = bucket_available(bucket)
    end = (date.fromisoformat(production_date) + timedelta(days=6)).isoformat()
    rows = c.execute("""SELECT * FROM demands WHERE plant=? AND product=? AND status!='Closed'
                        AND required_date<=? ORDER BY required_date, demand_id""",
                     (plant, product, end)).fetchall()
    n = len(rows)
    if n == 0:
        c.close()
        return {"plant": plant, "product": product, "production_date": production_date,
                "capacity": round(available, 2), "rule": "Rule 1 - no demand, capacity free",
                "allocations": [], "contribution": 0, "programme": 0, "total_value": 0}

    values = np.array([value_per_unit(c, r) for r in rows], dtype=float)
    ub = np.array([max(0.0, r["quantity"] - r["allocated"]) for r in rows], dtype=float)
    effective = np.array([v * planning_weight_cached(c, r["confidence"]) for v, r in zip(values, rows)])
    planning_demand = float(sum(r["quantity"] * planning_weight_cached(c, r["confidence"]) for r in rows))

    rule = "Rule 1 - capacity sufficient, allocate normally"
    if planning_demand > available:
        rule = "Rule 2 - capacity constrained, optimisation run"

    res = milp(c=-effective, integrality=np.zeros(n),
               bounds=Bounds(np.zeros(n), ub),
               constraints=LinearConstraint(np.ones((1, n)), -np.inf, available),
               options={"time_limit": 3})
    if not res.success:
        order = np.argsort(-effective)
        x = np.zeros(n)
        rem = available
        for j in order:
            q = min(ub[j], rem)
            x[j] = q
            rem -= q
            if rem <= 1e-9:
                break
    else:
        x = res.x

    allocations, tc, tp = [], 0.0, 0.0
    for r, a in zip(rows, x):
        a = float(max(0.0, min(float(a), max(0.0, r["quantity"] - r["allocated"]))))
        contribution = a * r["margin_per_unit"]
        potential = r["programme_days"] * r["programme_cost_per_day"]
        protected = potential * (a / max(r["quantity"], 1))
        action = "Allocate" if a >= r["quantity"] - r["allocated"] - 1e-6 else (
            "Partial" if a > 1e-6 else "Defer")
        tc += contribution
        tp += protected
        allocations.append({
            "demand_id": r["demand_id"],
            "name": r["project_name"] or r["customer_name"],
            "type": r["demand_type"],
            "product": r["product"],
            "quantity": r["quantity"],
            "already_allocated": r["allocated"],
            "recommended": round(a, 2),
            "margin": r["margin_per_unit"],
            "contribution": round(contribution, 2),
            "programme_potential": round(potential, 2),
            "programme_protected": round(protected, 2),
            "score": priority_score(c, r),
            "confidence": r["confidence"],
            "required_date": r["required_date"],
            "action": action,
        })
    allocations.sort(key=lambda a: -a["score"])
    c.close()
    return {"plant": plant, "product": product, "production_date": production_date,
            "capacity": round(available, 2),
            "planning_demand": round(planning_demand, 2),
            "rule": rule,
            "allocations": allocations,
            "contribution": round(tc, 2), "programme": round(tp, 2),
            "total_value": round(tc + tp, 2)}


def persist_recommendation(result, user: str = "system"):
    c = conn()
    c.execute("DELETE FROM allocations WHERE plant=? AND production_date=?",
              (result["plant"], result["production_date"]))
    now = datetime.now().isoformat()
    for a in result["allocations"]:
        c.execute("""INSERT INTO allocations(run_time,plant,production_date,demand_id,
                     recommended,score,contribution,programme_protected,decision,decided_by,reason)
                     VALUES(?,?,?,?,?,?,?,?,?,?,?)""",
                  (now, result["plant"], result["production_date"], a["demand_id"],
                   a["recommended"], a["score"], a["contribution"], a["programme_protected"],
                   a["action"], user, result["rule"]))
    c.commit()
    c.close()


# ------------------------------------------------------------- exceptions (rules 3,4,6)

def build_exceptions(plant: str):
    """Evaluate the configurable business rules against current data."""
    c = conn()
    out = []
    crit_thresh = get_rule(c, "critical_programme_threshold")
    fc_cap = get_rule(c, "forecast_capacity_cap_pct") / 100.0
    amber_util = get_rule(c, "amber_utilisation") / 100.0

    for b in c.execute("SELECT * FROM capacities WHERE plant=? ORDER BY production_date",
                       (plant,)).fetchall():
        avail = bucket_available(b)
        if avail <= 0:
            continue
        end = (date.fromisoformat(b["production_date"]) + timedelta(days=6)).isoformat()
        dems = c.execute("""SELECT * FROM demands WHERE plant=? AND product=? AND status!='Closed'
                            AND required_date>=? AND required_date<=?""",
                         (plant, b["product"], b["production_date"], end)).fetchall()
        if not dems:
            continue
        weighted = sum(d["quantity"] * planning_weight_cached(c, d["confidence"]) for d in dems)
        firm = sum(d["quantity"] for d in dems if d["confidence"] == "Firm")
        forecast = sum(d["quantity"] for d in dems if d["confidence"] == "Forecast")
        util = weighted / avail
        wk = b["production_date"]

        if weighted > avail:
            worst = max(dems, key=lambda d: d["programme_days"] * d["programme_cost_per_day"])
            expo = worst["programme_days"] * worst["programme_cost_per_day"]
            if expo >= crit_thresh:
                out.append({"level": "RED", "rule": "Rule 3 - Critical programme risk",
                            "title": f'{worst["project_name"] or worst["customer_name"]} at risk',
                            "detail": f'{wk}: {weighted - avail:,.0f} m3 shortage vs '
                                      f'{worst["project_name"] or worst["customer_name"]}; '
                                      f'programme exposure {expo:,.0f} RM',
                            "value": round(expo, 0), "week": wk})
            else:
                out.append({"level": "AMBER", "rule": "Rule 2 - Capacity constrained",
                            "title": f'{plant} {b["product"]} shortage {wk}',
                            "detail": f'Planning demand {weighted:,.0f} m3 > capacity {avail:,.0f} m3; '
                                      f'optimisation required', "value": round(weighted - avail, 0),
                            "week": wk})
        elif util >= amber_util:
            out.append({"level": "AMBER", "rule": "Utilisation watch",
                        "title": f'{plant} {b["product"]} tight {wk}',
                        "detail": f'{util * 100:.0f}% of available capacity consumed '
                                  f'(watch threshold {amber_util * 100:.0f}%)',
                        "value": round(util * 100, 0), "week": wk})

        if forecast > avail * fc_cap:
            out.append({"level": "AMBER", "rule": "Rule 4 - Low-confidence demand",
                        "title": f'Forecast demand heavy {wk}',
                        "detail": f'Forecast demand {forecast:,.0f} m3 exceeds '
                                  f'{fc_cap * 100:.0f}% cap of available capacity '
                                  f'({avail * fc_cap:,.0f} m3) - validate before planning',
                        "value": round(forecast, 0), "week": wk})

    # Rule 6: recent overrides above the extreme-trade-off threshold
    xt = get_rule(c, "extreme_tradeoff_threshold")
    for a in c.execute("""SELECT * FROM audits WHERE plant=? AND review_flag=1
                          ORDER BY id DESC LIMIT 5""", (plant,)).fetchall():
        out.append({"level": "RED", "rule": "Rule 6 - Extreme trade-off",
                    "title": f'Override on {a["demand_id"]} needs cross-functional review',
                    "detail": f'Value impact {abs(a["delta_value"]):,.0f} RM exceeds threshold '
                              f'{xt:,.0f} RM; reason: {a["reason"] or "-"}',
                    "value": abs(a["delta_value"]), "week": ""})
    c.close()
    return sorted(out, key=lambda e: 0 if e["level"] == "RED" else 1)


# ------------------------------------------------------------------- models

class DemandIn(BaseModel):
    demand_type: str = "External"
    customer_name: str = ""
    project_name: str = ""
    plant: str = "Plant 02"
    product: str = "AAC Block"
    quantity: float = Field(gt=0)
    required_date: str
    latest_date: str | None = None
    margin_per_unit: float = 0
    production_cost: float = 0
    programme_days: float = 0
    programme_cost_per_day: float = 0
    contractual_priority: float = 50
    urgency_score: float = 50
    confidence: str = "Firm"
    source_type: str = "Manual"
    source_reference: str = ""


class DecisionIn(BaseModel):
    demand_id: str
    actual: float
    reason: str = ""
    user: str = "demo-supervisor"


class ScenarioIn(BaseModel):
    plant: str = "Plant 02"
    production_date: str | None = None
    allocations: dict[str, float]
    created_by: str = "demo-supervisor"


class RuleIn(BaseModel):
    value: float


class AIReviewIn(BaseModel):
    action: str  # approve | edit | reject
    user: str = "demo-scheduler"
    edits: dict | None = None


# ------------------------------------------------------------------- helpers

def demand_dict(r) -> dict:
    d = dict(r)
    d["programme_exposure"] = round(r["programme_days"] * r["programme_cost_per_day"], 2)
    return d


def insert_demand(c, d: DemandIn, source_ref: str = "") -> str:
    did = f"D{datetime.now().strftime('%m%d%H%M%S%f')[:-3]}"
    now = datetime.now().isoformat()
    c.execute("""INSERT INTO demands(demand_id,demand_type,customer_name,project_name,plant,
        product,quantity,required_date,latest_date,margin_per_unit,production_cost,
        programme_days,programme_cost_per_day,contractual_priority,urgency_score,confidence,
        source_type,source_reference,created_at,updated_at)
        VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
        (did, d.demand_type, d.customer_name, d.project_name, d.plant, d.product, d.quantity,
         d.required_date, d.latest_date, d.margin_per_unit, d.production_cost, d.programme_days,
         d.programme_cost_per_day, d.contractual_priority, d.urgency_score, d.confidence,
         d.source_type, source_ref or d.source_reference, now, now))
    return did


# ------------------------------------------------------------------- routes

@app.get("/")
def home():
    return FileResponse(os.path.join(BASE, "static", "index.html"))


@app.get("/api/meta")
def meta():
    c = conn()
    plants = [r["name"] for r in c.execute("SELECT name FROM plants ORDER BY name")]
    products = [r["name"] for r in c.execute("SELECT name FROM products ORDER BY name")]
    c.close()
    return {"plants": plants, "products": products,
            "today": DEMO_TODAY.isoformat(),
            "confidence_weights": {"Firm": planning_weight("Firm"),
                                   "Probable": planning_weight("Probable"),
                                   "Forecast": planning_weight("Forecast")}}


@app.get("/api/dashboard/today")
def dashboard_today(plant: str = "Plant 02"):
    c = conn()
    buckets = [b for b in capacity_rows(plant) if b["available"] > 0]
    if not buckets:
        c.close()
        return {"plant": plant, "buckets": []}
    b0 = buckets[0]
    result = allocate_bucket(plant, b0["production_date"])
    persist_recommendation(result)
    end = (date.fromisoformat(b0["production_date"]) + timedelta(days=6)).isoformat()
    dems = c.execute("""SELECT * FROM demands WHERE plant=? AND product=? AND status!='Closed'
                        AND required_date<=?""",
                     (plant, b0["product"], end)).fetchall()
    firm = sum(d["quantity"] for d in dems if d["confidence"] == "Firm")
    weighted = sum(d["quantity"] * planning_weight_cached(c, d["confidence"]) for d in dems)
    exceptions = build_exceptions(plant)
    c.close()
    return {"plant": plant, "week": b0["production_date"], "product": b0["product"],
            "capacity": b0["available"], "firm_demand": firm,
            "planning_demand": round(weighted, 2),
            "shortage": round(max(0.0, weighted - b0["available"]), 2),
            "rule": result["rule"],
            "recommendation": result,
            "exceptions": exceptions[:8]}


@app.get("/api/dashboard/12-week")
def dashboard_12week(plant: str = "Plant 02"):
    """Rolling demand-vs-capacity view per product week (proposal screen 3)."""
    c = conn()
    out = []
    for b in c.execute("SELECT * FROM capacities WHERE plant=? ORDER BY product, production_date",
                       (plant,)).fetchall():
        end = (date.fromisoformat(b["production_date"]) + timedelta(days=6)).isoformat()
        dems = c.execute("""SELECT * FROM demands WHERE plant=? AND product=? AND status!='Closed'
                            AND required_date>=? AND required_date<=?""",
                         (plant, b["product"], b["production_date"], end)).fetchall()
        firm = sum(d["quantity"] for d in dems if d["confidence"] == "Firm")
        probable = sum(d["quantity"] * get_rule(c, "cw_probable")
                       for d in dems if d["confidence"] == "Probable")
        forecast = sum(d["quantity"] * get_rule(c, "cw_forecast")
                       for d in dems if d["confidence"] == "Forecast")
        planning = firm + probable + forecast
        avail = bucket_available(b)
        if planning > avail:
            risk = "RED"
        elif planning > avail * get_rule(c, "amber_utilisation") / 100.0:
            risk = "AMBER"
        else:
            risk = "GREEN"
        worst = max(dems, key=lambda d: d["programme_days"] * d["programme_cost_per_day"],
                    default=None)
        out.append({"product": b["product"], "week": b["production_date"],
                    "theoretical": b["theoretical"], "available": round(avail, 2),
                    "firm": round(firm, 2), "probable": round(probable, 2),
                    "forecast": round(forecast, 2), "planning": round(planning, 2),
                    "risk": risk,
                    "largest_risk": ({"name": worst["project_name"] or worst["customer_name"],
                                      "quantity": worst["quantity"],
                                      "programme_exposure": worst["programme_days"] * worst["programme_cost_per_day"]}
                                     if worst and worst["programme_days"] else None)})
    c.close()
    return {"plant": plant, "today": DEMO_TODAY.isoformat(), "weeks": out}


@app.get("/api/demands")
def list_demands(plant: str | None = None, demand_type: str | None = None,
                 confidence: str | None = None, status: str | None = None):
    sql = "SELECT * FROM demands WHERE 1=1"
    args = []
    if plant:
        sql += " AND plant=?"; args.append(plant)
    if demand_type:
        sql += " AND demand_type=?"; args.append(demand_type)
    if confidence:
        sql += " AND confidence=?"; args.append(confidence)
    if status:
        sql += " AND status=?"; args.append(status)
    sql += " ORDER BY required_date, demand_id"
    c = conn()
    rows = [demand_dict(r) for r in c.execute(sql, args).fetchall()]
    c.close()
    return rows


@app.post("/api/demands")
def create_demand(d: DemandIn):
    c = conn()
    if not c.execute("SELECT 1 FROM plants WHERE name=?", (d.plant,)).fetchone():
        c.close(); raise HTTPException(400, f"Unknown plant {d.plant}")
    if not c.execute("SELECT 1 FROM products WHERE name=?", (d.product,)).fetchone():
        c.close(); raise HTTPException(400, f"Unknown product {d.product}")
    did = insert_demand(c, d)
    c.commit(); c.close()
    return {"demand_id": did}


@app.put("/api/demands/{demand_id}")
def update_demand(demand_id: str, d: DemandIn):
    c = conn()
    if not c.execute("SELECT 1 FROM demands WHERE demand_id=?", (demand_id,)).fetchone():
        c.close(); raise HTTPException(404, "Demand not found")
    now = datetime.now().isoformat()
    c.execute("""UPDATE demands SET demand_type=?,customer_name=?,project_name=?,plant=?,
        product=?,quantity=?,required_date=?,latest_date=?,margin_per_unit=?,production_cost=?,
        programme_days=?,programme_cost_per_day=?,contractual_priority=?,urgency_score=?,
        confidence=?,source_type=?,updated_at=? WHERE demand_id=?""",
        (d.demand_type, d.customer_name, d.project_name, d.plant, d.product, d.quantity,
         d.required_date, d.latest_date, d.margin_per_unit, d.production_cost, d.programme_days,
         d.programme_cost_per_day, d.contractual_priority, d.urgency_score, d.confidence,
         d.source_type, now, demand_id))
    c.commit(); c.close()
    return {"ok": True}


@app.get("/api/capacity")
def get_capacity(plant: str = "Plant 02"):
    return capacity_rows(plant)


@app.put("/api/capacity/{plant}/{product}/{production_date}")
def update_capacity(plant: str, product: str, production_date: str, payload: dict):
    allowed = {"theoretical", "maintenance", "downtime", "changeover", "committed"}
    sets = ", ".join(f"{k}=?" for k in payload if k in allowed)
    if not sets:
        raise HTTPException(400, "Nothing to update")
    vals = [v for k, v in payload.items() if k in allowed]
    c = conn()
    cur = c.execute(f"UPDATE capacities SET {sets} WHERE plant=? AND product=? AND production_date=?",
                    (*vals, plant, product, production_date))
    if cur.rowcount == 0:
        c.close(); raise HTTPException(404, "Capacity bucket not found")
    c.commit(); c.close()
    return {"ok": True}


# ------------------------------------------------- allocation + human control

@app.post("/api/allocation/run")
def run_allocation(plant: str = "Plant 02", production_date: str | None = None):
    """Re-run the optimiser for a bucket and persist the recommendation."""
    if production_date is None:
        rows = capacity_rows(plant)
        if not rows:
            raise HTTPException(404, f"No capacity for {plant}")
        production_date = rows[0]["production_date"]
    result = allocate_bucket(plant, production_date)
    persist_recommendation(result)
    return result


@app.get("/api/allocation/recommendation")
def get_recommendation(plant: str = "Plant 02", production_date: str | None = None):
    c = conn()
    if production_date is None:
        row = c.execute("""SELECT DISTINCT production_date FROM allocations WHERE plant=?
                           ORDER BY run_time DESC, production_date LIMIT 1""", (plant,)).fetchone()
        if row is None:
            c.close()
            return run_allocation(plant)
        production_date = row["production_date"]
    rows = c.execute("""SELECT * FROM allocations WHERE plant=? AND production_date=?
                        ORDER BY score DESC""", (plant, production_date)).fetchall()
    c.close()
    if not rows:
        return run_allocation(plant, production_date)
    return {"plant": plant, "production_date": production_date,
            "allocations": [dict(r) for r in rows]}


@app.post("/api/allocation/approve")
def approve_allocation(plant: str = "Plant 02", user: str = "demo-supervisor"):
    """Accept the full recommendation (Rule 1/2 compliant)."""
    rec = get_recommendation(plant)
    c = conn()
    for a in rec["allocations"]:
        c.execute("UPDATE demands SET allocated=allocated+?, status='Allocated', updated_at=? "
                  "WHERE demand_id=?", (a["recommended"], datetime.now().isoformat(), a["demand_id"]))
        c.execute("UPDATE allocations SET decision='Accepted', decided_by=?, reason=? "
                  "WHERE demand_id=? AND production_date=?",
                  (user, "Supervisor accepted recommendation", a["demand_id"], rec["production_date"]))
    c.commit(); c.close()
    return {"ok": True, "accepted": len(rec["allocations"])}


@app.post("/api/allocation/override")
def override_allocation(d: DecisionIn, plant: str = "Plant 02"):
    """Supervisor modifies one demand's allocation. Reason is mandatory
    (Rule 5); large value impact triggers cross-functional review (Rule 6)."""
    if not d.reason.strip():
        raise HTTPException(400, "Rule 5 - a reason is required for every override")
    c = conn()
    rec = c.execute("""SELECT * FROM allocations WHERE demand_id=? ORDER BY id DESC LIMIT 1""",
                    (d.demand_id,)).fetchone()
    dem = c.execute("SELECT * FROM demands WHERE demand_id=?", (d.demand_id,)).fetchone()
    if rec is None or dem is None:
        c.close(); raise HTTPException(404, "Run the allocation first; demand not found")
    if d.actual > dem["quantity"]:
        c.close(); raise HTTPException(400, f"Cannot allocate more than requested ({dem['quantity']})")

    delta_value = (d.actual - rec["recommended"]) * value_per_unit(c, dem)
    xt = get_rule(c, "extreme_tradeoff_threshold")
    review_flag = 1 if abs(delta_value) >= xt else 0
    now = datetime.now().isoformat()
    c.execute("""INSERT INTO audits(timestamp,plant,demand_id,recommended,actual,delta_value,
                 reason,user,review_flag) VALUES(?,?,?,?,?,?,?,?,?)""",
              (now, plant, d.demand_id, rec["recommended"], d.actual, round(delta_value, 2),
               d.reason, d.user, review_flag))
    c.execute("UPDATE demands SET allocated=?, status='Allocated', updated_at=? WHERE demand_id=?",
              (d.actual, now, d.demand_id))
    c.execute("UPDATE allocations SET decision='Overridden', decided_by=?, reason=? "
              "WHERE demand_id=? AND production_date=?",
              (d.user, d.reason, d.demand_id, rec["production_date"]))
    c.commit()
    exceptions = build_exceptions(plant) if review_flag else []
    c.close()
    return {"ok": True, "delta_value": round(delta_value, 2), "review_required": bool(review_flag),
            "exceptions": exceptions}


@app.get("/api/audit")
def audit_trail(plant: str | None = None):
    sql = "SELECT * FROM audits"
    args = []
    if plant:
        sql += " WHERE plant=?"; args.append(plant)
    sql += " ORDER BY id DESC LIMIT 100"
    c = conn()
    rows = [dict(r) for r in c.execute(sql, args).fetchall()]
    c.close()
    return rows


# ------------------------------------------------------------- scenario tool

@app.post("/api/scenario/run")
def run_scenario(s: ScenarioIn):
    """Evaluate a what-if allocation and compare it with the current
    recommendation - the 'aha' comparison from proposal section 38."""
    c = conn()
    if s.production_date is None:
        rows = capacity_rows(s.plant)
        if not rows:
            c.close(); raise HTTPException(404, f"No capacity for {s.plant}")
        s.production_date = rows[0]["production_date"]
    product = None
    for b in capacity_rows(s.plant):
        if b["production_date"] == s.production_date:
            product = b["product"]
            available = b["available"]
            break
    if product is None:
        c.close(); raise HTTPException(404, "Capacity bucket not found")

    dems = {r["demand_id"]: r for r in c.execute(
        "SELECT * FROM demands WHERE plant=? AND product=? AND status!='Closed'",
        (s.plant, product)).fetchall()}
    total = sum(max(0.0, v) for v in s.allocations.values())
    if total > available:
        c.close()
        raise HTTPException(400, f"Scenario allocates {total:,.0f} m3 but only {available:,.0f} m3 available")
    contribution = programme = 0.0
    details = []
    for did, q in s.allocations.items():
        if did not in dems:
            continue
        r = dems[did]
        q = min(max(0.0, q), r["quantity"])
        contribution += q * r["margin_per_unit"]
        programme += (r["programme_days"] * r["programme_cost_per_day"]) * (q / max(r["quantity"], 1))
        details.append({"demand_id": did, "name": r["project_name"] or r["customer_name"],
                        "quantity": q})
    total_value = contribution + programme
    c.execute("""INSERT INTO scenarios(run_time,plant,production_date,created_by,
                 allocations_json,contribution,programme,total_value,vs_recommendation)
                 VALUES(?,?,?,?,?,?,?,?,0)""",
              (datetime.now().isoformat(), s.plant, s.production_date, s.created_by,
               json.dumps(s.allocations), round(contribution, 2), round(programme, 2),
               round(total_value, 2)))
    c.commit()
    rec = c.execute("""SELECT * FROM allocations WHERE plant=? AND production_date=?""",
                    (s.plant, s.production_date)).fetchall()
    rec_contribution = sum(r["contribution"] for r in rec)
    rec_programme = sum(r["programme_protected"] for r in rec)
    rec_total = rec_contribution + rec_programme
    c.close()
    return {"plant": s.plant, "production_date": s.production_date,
            "capacity": available, "allocated": round(total, 2),
            "contribution": round(contribution, 2), "programme": round(programme, 2),
            "total_value": round(total_value, 2),
            "recommendation": {"contribution": round(rec_contribution, 2),
                               "programme": round(rec_programme, 2),
                               "total_value": round(rec_total, 2)},
            "delta": {"contribution": round(contribution - rec_contribution, 2),
                      "programme": round(programme - rec_programme, 2),
                      "total_value": round(total_value - rec_total, 2)},
            "details": details}


@app.get("/api/scenario/history")
def scenario_history():
    c = conn()
    rows = c.execute("SELECT * FROM scenarios ORDER BY id DESC LIMIT 20").fetchall()
    c.close()
    return [dict(r) for r in rows]


# ------------------------------------------------------------- exceptions/KPI

@app.get("/api/exceptions")
def get_exceptions(plant: str = "Plant 02"):
    return build_exceptions(plant)


@app.get("/api/kpis")
def get_kpis():
    c = conn()
    rows = [dict(r) for r in c.execute("SELECT * FROM kpis ORDER BY id").fetchall()]
    c.close()
    return rows


@app.get("/api/rules")
def get_rules():
    c = conn()
    rows = [dict(r) for r in c.execute("SELECT * FROM rules ORDER BY key").fetchall()]
    c.close()
    return rows


@app.put("/api/rules/{key}")
def set_rule(key: str, r: RuleIn):
    c = conn()
    cur = c.execute("UPDATE rules SET value=? WHERE key=?", (r.value, key))
    if cur.rowcount == 0:
        c.close(); raise HTTPException(404, "Unknown rule key")
    c.commit(); c.close()
    return {"ok": True}


# ------------------------------------------------------------- excel import
# Proposal section 42: read spreadsheet -> map columns -> validate -> import.

COLUMN_MAP = {
    "demand_id": ["demand_id", "id", "order id", "ref"],
    "demand_type": ["demand_type", "type", "internal/external", "customer type"],
    "customer_name": ["customer_name", "customer", "contractor"],
    "project_name": ["project_name", "project", "site"],
    "plant": ["plant", "plant_id", "factory"],
    "product": ["product", "product_id", "item"],
    "quantity": ["quantity", "qty", "required qty", "volume", "m3"],
    "required_date": ["required_date", "delivery date", "required by", "due", "date"],
    "latest_date": ["latest_date", "latest acceptable date", "latest by"],
    "margin_per_unit": ["margin_per_unit", "margin", "contribution margin", "price"],
    "programme_days": ["programme_days", "programme delay days", "delay days"],
    "programme_cost_per_day": ["programme_cost_per_day", "delay cost per day", "cost per day"],
    "confidence": ["confidence", "status", "certainty"],
}


def map_columns(cols):
    mapping = {}
    lower = {str(col).strip().lower(): col for col in cols}
    for field, aliases in COLUMN_MAP.items():
        for alias in aliases:
            if alias in lower:
                mapping[field] = lower[alias]
                break
    return mapping


def parse_import(file_bytes: bytes, filename: str):
    import pandas as pd
    try:
        if filename.lower().endswith((".xlsx", ".xls")):
            df = pd.read_excel(io.BytesIO(file_bytes))
        else:
            df = pd.read_csv(io.BytesIO(file_bytes))
    except Exception as e:
        raise HTTPException(400, f"Could not parse file: {e}")
    df = df.dropna(how="all")
    mapping = map_columns(df.columns)
    required = {"demand_type", "quantity", "required_date"}
    missing = required - set(mapping)
    c = conn()
    known_products = {r["name"] for r in c.execute("SELECT name FROM products")}
    known_plants = {r["name"] for r in c.execute("SELECT name FROM plants")}
    existing = {r["demand_id"] for r in c.execute("SELECT demand_id FROM demands")}
    c.close()

    rows, errors = [], []
    for i, (_, raw) in enumerate(df.iterrows(), start=2):  # header = row 1
        def val(field, default=""):
            col = mapping.get(field)
            if col is None:
                return default
            v = raw[col]
            return "" if pd.isna(v) else v
        row = {f: val(f) for f in COLUMN_MAP}
        row_errors = []
        dtype = str(row["demand_type"]).strip().title()
        if dtype not in ("Internal", "External"):
            row_errors.append(f"type '{row['demand_type']}' not Internal/External")
        try:
            qty = float(row["quantity"])
            if qty <= 0:
                row_errors.append("quantity must be > 0")
        except (TypeError, ValueError):
            qty = 0
            row_errors.append("quantity missing or not numeric")
        try:
            req = pd.to_datetime(row["required_date"]).date().isoformat()
        except Exception:
            req = ""
            row_errors.append("required_date missing or unparseable")
        product = str(row["product"]).strip() or "AAC Block"
        if product not in known_products:
            row_errors.append(f"unknown product '{product}'")
        plant = str(row["plant"]).strip() or "Plant 02"
        if plant not in known_plants:
            row_errors.append(f"unknown plant '{plant}'")
        conf = str(row["confidence"]).strip().title()
        conf = conf if conf in ("Firm", "Probable", "Forecast") else "Probable"
        src_ref = str(row.get("demand_id", "")).strip()
        if src_ref and src_ref in existing:
            row_errors.append(f"duplicate of existing demand {src_ref}")
        try:
            margin = float(row["margin_per_unit"] or 0)
        except (TypeError, ValueError):
            margin = 0
        try:
            pdays = float(row["programme_days"] or 0)
            pcost = float(row["programme_cost_per_day"] or 0)
        except (TypeError, ValueError):
            pdays, pcost = 0, 0
        rows.append({"row": i, "source_ref": src_ref, "demand_type": dtype,
                     "customer_name": str(row["customer_name"]).strip(),
                     "project_name": str(row["project_name"]).strip(),
                     "plant": plant, "product": product, "quantity": qty,
                     "required_date": req,
                     "latest_date": "", "margin_per_unit": margin,
                     "programme_days": pdays, "programme_cost_per_day": pcost,
                     "confidence": conf, "valid": not row_errors,
                     "errors": row_errors})
        if row_errors:
            errors.append({"row": i, "errors": row_errors})
    return {"mapping": {k: str(v) for k, v in mapping.items()},
            "total": len(rows), "valid": sum(1 for r in rows if r["valid"]),
            "invalid": len(rows) - sum(1 for r in rows if r["valid"]),
            "rows": rows, "errors": errors}


@app.post("/api/import/preview")
async def import_preview(file: UploadFile = File(...)):
    content = await file.read()
    return parse_import(content, file.filename or "upload.csv")


@app.post("/api/import/commit")
def import_commit(payload: dict):
    rows = payload.get("rows", [])
    if not rows:
        raise HTTPException(400, "No rows to import")
    c = conn()
    imported = []
    for r in rows:
        if not r.get("valid", False):
            continue
        d = DemandIn(demand_type=r.get("demand_type", "External"),
                     customer_name=r.get("customer_name", ""),
                     project_name=r.get("project_name", ""),
                     plant=r.get("plant", "Plant 02"), product=r.get("product", "AAC Block"),
                     quantity=float(r["quantity"]), required_date=r["required_date"],
                     latest_date=r.get("latest_date") or None,
                     margin_per_unit=float(r.get("margin_per_unit") or 0),
                     programme_days=float(r.get("programme_days") or 0),
                     programme_cost_per_day=float(r.get("programme_cost_per_day") or 0),
                     confidence=r.get("confidence", "Probable"), source_type="Excel Import")
        did = insert_demand(c, d, source_ref=r.get("source_ref", ""))
        imported.append(did)
    c.commit(); c.close()
    return {"imported": len(imported), "demand_ids": imported}


# ------------------------------------------------------------- AI intake
# Proposal sections 40-43: AI extracts, human validates, decisions stay
# rule-based. This extractor is deliberately regex/rules based for the MVP.

PRODUCT_HINTS = {"aac block": "AAC Block", "aac panel": "AAC Panel",
                 "block": "AAC Block", "panel": "AAC Panel",
                 "ready mix": "Ready-Mix", "readymix": "Ready-Mix",
                 "concrete": "Ready-Mix", "rm": "Ready-Mix"}


def rule_based_extract(text: str) -> dict:
    low = text.lower()
    qty_m = re.search(r"(\d+(?:\.\d+)?)\s*(?:m3|m³|cbm|cubes?|cube)\b", low)
    qty = float(qty_m.group(1)) if qty_m else 0
    project_m = re.search(r"(?:for|project|site)\s+([a-zA-Z0-9 _-]+?)(?=\s+by\b|\s+on\b|\.|,|$)", text, re.I)
    project = project_m.group(1).strip() if project_m else "Unknown Project"
    product = next((v for k, v in PRODUCT_HINTS.items() if k in low), "AAC Block")
    urgency = "high" if any(w in low for w in ("urgent", "pushing", "asap", "critical")) else "normal"
    conf = "Firm" if any(w in low for w in ("confirmed", "po issued", "firm")) else \
        ("Forecast" if any(w in low for w in ("forecast", "pipeline", "later")) else "Probable")
    req = DEMO_TODAY.isoformat()
    if "friday" in low:
        req = (DEMO_TODAY + timedelta(days=(4 - DEMO_TODAY.weekday()) % 7 or 7)).isoformat()
    elif "monday" in low:
        req = (DEMO_TODAY + timedelta(days=(7 - DEMO_TODAY.weekday()) % 7 or 7)).isoformat()
    elif "next week" in low:
        req = (DEMO_TODAY + timedelta(days=7)).isoformat()
    margin = float(re.search(r"rm\s?(\d+(?:\.\d+)?)", low).group(1)) if re.search(r"rm\s?\d", low) else 0
    extracted = {"project": project, "quantity": qty, "unit": "m3",
                 "required_date": req, "product": product, "urgency": urgency,
                 "margin_per_unit": margin, "confidence": conf, "source": "WhatsApp"}
    confidence = 0.88 if qty and project != "Unknown Project" else 0.55
    return extracted, round(confidence, 2)


@app.post("/api/ai/extract")
def ai_extract(payload: dict):
    text = (payload.get("text") or "").strip()
    if not text:
        raise HTTPException(400, "Text required")
    extracted, confidence = rule_based_extract(text)
    c = conn()
    cur = c.execute("INSERT INTO ai_intake(timestamp,raw_text,extracted_json,confidence) "
                    "VALUES(?,?,?,?)",
                    (datetime.now().isoformat(), text, json.dumps(extracted), confidence))
    c.commit()
    intake_id = cur.lastrowid
    c.close()
    return {"id": intake_id, "extracted": extracted, "confidence": confidence,
            "status": "Pending Review"}


@app.get("/api/ai/intake")
def ai_intake_list(status: str | None = None):
    sql = "SELECT * FROM ai_intake"
    args = []
    if status:
        sql += " WHERE status=?"; args.append(status)
    sql += " ORDER BY id DESC LIMIT 50"
    c = conn()
    rows = []
    for r in c.execute(sql, args).fetchall():
        d = dict(r)
        d["extracted"] = json.loads(d.pop("extracted_json"))
        rows.append(d)
    c.close()
    return rows


@app.post("/api/ai/intake/{intake_id}/review")
def ai_review(intake_id: int, body: AIReviewIn):
    c = conn()
    row = c.execute("SELECT * FROM ai_intake WHERE id=?", (intake_id,)).fetchone()
    if row is None:
        c.close(); raise HTTPException(404, "Intake record not found")
    extracted = json.loads(row["extracted_json"])
    if body.edits:
        extracted.update({k: v for k, v in body.edits.items() if k in extracted})
    if body.action == "reject":
        c.execute("UPDATE ai_intake SET status='Rejected', reviewed_by=? WHERE id=?",
                  (body.user, intake_id))
        c.commit(); c.close()
        return {"ok": True, "status": "Rejected"}
    if body.action not in ("approve", "edit"):
        c.close(); raise HTTPException(400, "action must be approve | edit | reject")
    if not extracted.get("quantity"):
        c.close(); raise HTTPException(400, "Quantity required before approving")
    d = DemandIn(demand_type="Internal" if extracted.get("project") else "External",
                 project_name=extracted.get("project", ""),
                 plant="Plant 02", product=extracted.get("product", "AAC Block"),
                 quantity=float(extracted["quantity"]),
                 required_date=extracted.get("required_date", DEMO_TODAY.isoformat()),
                 margin_per_unit=float(extracted.get("margin_per_unit") or 0),
                 programme_days=float(extracted.get("programme_days") or 3) if extracted.get("urgency") == "high" else 0,
                 programme_cost_per_day=12000 if extracted.get("urgency") == "high" else 0,
                 confidence=extracted.get("confidence", "Probable"),
                 source_type="AI / WhatsApp")
    did = insert_demand(c, d, source_ref=f"ai-intake-{intake_id}")
    c.execute("UPDATE ai_intake SET status='Approved', reviewed_by=?, demand_id=? WHERE id=?",
              (body.user, did, intake_id))
    c.commit(); c.close()
    return {"ok": True, "status": "Approved", "demand_id": did}


# ------------------------------------------------------------- reset

@app.post("/api/reset")
def reset():
    c = conn()
    for t in ("demands", "allocations", "audits", "ai_intake", "scenarios"):
        c.execute(f"DELETE FROM {t}")
    for t in SEED_DEMANDS:
        (did, dtype, cust, proj, plant, prod, qty, req, late, margin,
         pdays, pcost, cp, urg, conf, src) = t
        c.execute("""INSERT INTO demands(demand_id,demand_type,customer_name,project_name,
            plant,product,quantity,required_date,latest_date,margin_per_unit,
            programme_days,programme_cost_per_day,contractual_priority,urgency_score,
            confidence,source_type,created_at,updated_at)
            VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (did, dtype, cust, proj, plant, prod, qty, dstr(req), dstr(late),
             margin, pdays, pcost, cp, urg, conf, src,
             datetime.now().isoformat(), datetime.now().isoformat()))
    c.commit(); c.close()
    return {"ok": True}
