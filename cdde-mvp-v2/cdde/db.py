"""SQLite persistence layer with WAL mode, composite indexes, and rule caching.

Designed for low latency and high efficiency:
- Single connection per HTTP request via FastAPI dependency (`db_dep`)
- PRAGMA journal_mode=WAL, synchronous=NORMAL, foreign_keys=ON, busy_timeout=5000
- In-memory rules cache invalidated atomically on rule update or reset
- Optional query counter hook for regression-testing N+1 elimination
"""

from __future__ import annotations

import os
import sqlite3
import threading
from contextlib import contextmanager
from typing import Generator

from cdde import config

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
  unit TEXT DEFAULT 'm3',
  default_min_batch REAL DEFAULT 0,
  default_changeover_penalty REAL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS projects (
  id INTEGER PRIMARY KEY,
  project_name TEXT UNIQUE NOT NULL,
  plant TEXT NOT NULL,
  milestone TEXT DEFAULT '',
  deadline TEXT DEFAULT '',
  delay_cost_per_day REAL DEFAULT 0,
  criticality TEXT DEFAULT 'Standard' CHECK(criticality IN ('Critical','High','Standard')),
  validated_by TEXT DEFAULT ''
);

CREATE TABLE IF NOT EXISTS customers (
  id INTEGER PRIMARY KEY,
  customer_name TEXT UNIQUE NOT NULL,
  contract_priority REAL DEFAULT 50,
  min_commitment_pct REAL DEFAULT 0,
  tier TEXT DEFAULT 'Standard'
);

CREATE TABLE IF NOT EXISTS users (
  id INTEGER PRIMARY KEY,
  username TEXT UNIQUE NOT NULL,
  display_name TEXT NOT NULL,
  role TEXT NOT NULL CHECK(role IN ('plant_scheduler','plant_supervisor','commercial_rep','review_committee')),
  password_hash TEXT NOT NULL,
  active INTEGER DEFAULT 1
);

CREATE TABLE IF NOT EXISTS demands (
  id INTEGER PRIMARY KEY,
  demand_id TEXT UNIQUE NOT NULL,
  demand_type TEXT NOT NULL CHECK(demand_type IN ('Internal','External')),
  customer_name TEXT DEFAULT '',
  project_name TEXT DEFAULT '',
  plant TEXT NOT NULL,
  product TEXT NOT NULL,
  quantity REAL NOT NULL CHECK(quantity > 0),
  allocated REAL DEFAULT 0 CHECK(allocated >= 0),
  min_commitment REAL DEFAULT 0 CHECK(min_commitment >= 0),
  min_batch_size REAL DEFAULT 0 CHECK(min_batch_size >= 0),
  required_date TEXT NOT NULL,
  latest_date TEXT,
  margin_per_unit REAL DEFAULT 0,
  production_cost REAL DEFAULT 180,
  operational_penalty REAL DEFAULT 0,
  programme_days REAL DEFAULT 0 CHECK(programme_days >= 0),
  programme_cost_per_day REAL DEFAULT 0 CHECK(programme_cost_per_day >= 0),
  programme_mode TEXT DEFAULT 'proportional' CHECK(programme_mode IN ('proportional','threshold')),
  critical_fulfilment_pct REAL DEFAULT 90 CHECK(critical_fulfilment_pct > 0 AND critical_fulfilment_pct <= 100),
  contractual_priority REAL DEFAULT 50 CHECK(contractual_priority >= 0 AND contractual_priority <= 100),
  urgency_score REAL DEFAULT 50 CHECK(urgency_score >= 0 AND urgency_score <= 100),
  confidence TEXT DEFAULT 'Firm' CHECK(confidence IN ('Firm','Probable','Forecast')),
  status TEXT DEFAULT 'Open' CHECK(status IN ('Open','Partial','Allocated','Deferred','Closed')),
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
  theoretical REAL NOT NULL CHECK(theoretical >= 0),
  maintenance REAL DEFAULT 0 CHECK(maintenance >= 0),
  downtime REAL DEFAULT 0 CHECK(downtime >= 0),
  changeover REAL DEFAULT 0 CHECK(changeover >= 0),
  committed REAL DEFAULT 0 CHECK(committed >= 0),
  stock_on_hand REAL DEFAULT 0 CHECK(stock_on_hand >= 0),
  UNIQUE(plant, product, production_date)
);

CREATE TABLE IF NOT EXISTS allocations (
  id INTEGER PRIMARY KEY,
  run_id TEXT NOT NULL,
  run_time TEXT NOT NULL,
  plant TEXT NOT NULL,
  product TEXT NOT NULL,
  production_date TEXT NOT NULL,
  solver_engine TEXT DEFAULT 'builtin-exact-milp',
  programme_mode TEXT DEFAULT 'proportional',
  demand_id TEXT NOT NULL,
  recommended REAL NOT NULL,
  score REAL NOT NULL,
  economic_value_per_unit REAL DEFAULT 0,
  contribution REAL NOT NULL,
  programme_protected REAL NOT NULL,
  decision TEXT DEFAULT 'Recommended',
  decided_by TEXT DEFAULT '',
  reason TEXT DEFAULT '',
  explanation_json TEXT DEFAULT '{}'
);

CREATE TABLE IF NOT EXISTS audits (
  id INTEGER PRIMARY KEY,
  timestamp TEXT NOT NULL,
  plant TEXT NOT NULL,
  product TEXT DEFAULT '',
  production_date TEXT DEFAULT '',
  demand_id TEXT NOT NULL,
  action_type TEXT DEFAULT 'Override' CHECK(action_type IN ('Accept','Override','Review')),
  recommended REAL NOT NULL,
  actual REAL NOT NULL,
  delta_value REAL DEFAULT 0,
  reason TEXT DEFAULT '',
  user TEXT DEFAULT 'demo-supervisor',
  user_role TEXT DEFAULT 'plant_supervisor',
  review_flag INTEGER DEFAULT 0,
  review_status TEXT DEFAULT 'None' CHECK(review_status IN ('None','Pending','Approved','Reverted','Escalated')),
  reviewed_by TEXT DEFAULT '',
  review_notes TEXT DEFAULT '',
  reviewed_at TEXT DEFAULT ''
);

CREATE TABLE IF NOT EXISTS scenarios (
  id INTEGER PRIMARY KEY,
  run_time TEXT NOT NULL,
  name TEXT DEFAULT 'Ad-hoc Scenario',
  plant TEXT NOT NULL,
  product TEXT NOT NULL,
  production_date TEXT NOT NULL,
  created_by TEXT DEFAULT 'demo-supervisor',
  allocations_json TEXT NOT NULL,
  contribution REAL NOT NULL,
  programme REAL NOT NULL,
  total_value REAL NOT NULL,
  vs_recommendation REAL DEFAULT 0,
  vs_contribution REAL DEFAULT 0,
  vs_programme REAL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS ai_intake (
  id INTEGER PRIMARY KEY,
  timestamp TEXT NOT NULL,
  source_type TEXT DEFAULT 'WhatsApp',
  raw_text TEXT NOT NULL,
  extracted_json TEXT NOT NULL,
  field_confidence_json TEXT DEFAULT '{}',
  candidates_json TEXT DEFAULT '{}',
  duplicate_warning TEXT DEFAULT '',
  confidence REAL NOT NULL,
  status TEXT DEFAULT 'Pending Review' CHECK(status IN ('Pending Review','Approved','Rejected')),
  reviewed_by TEXT DEFAULT '',
  demand_id TEXT DEFAULT ''
);

CREATE TABLE IF NOT EXISTS historical_demand (
  id INTEGER PRIMARY KEY,
  plant TEXT NOT NULL,
  product TEXT NOT NULL,
  week_start TEXT NOT NULL,
  actual_qty REAL NOT NULL,
  forecast_qty REAL NOT NULL,
  seasonality_idx REAL DEFAULT 1.0,
  UNIQUE(plant, product, week_start)
);

CREATE TABLE IF NOT EXISTS rules (
  key TEXT PRIMARY KEY,
  value REAL NOT NULL,
  category TEXT DEFAULT 'general',
  unit TEXT DEFAULT '',
  description TEXT DEFAULT ''
);

CREATE TABLE IF NOT EXISTS kpis (
  id INTEGER PRIMARY KEY,
  name TEXT UNIQUE NOT NULL,
  before_val REAL NOT NULL,
  pilot_val REAL NOT NULL,
  unit TEXT DEFAULT '',
  direction TEXT DEFAULT 'down' CHECK(direction IN ('down','up')),
  target_desc TEXT DEFAULT '',
  rm_per_unit_factor REAL DEFAULT 0
);

CREATE INDEX IF NOT EXISTS idx_demands_plant_prod_status_date
  ON demands(plant, product, status, required_date);
CREATE INDEX IF NOT EXISTS idx_demands_plant_date
  ON demands(plant, required_date);
CREATE INDEX IF NOT EXISTS idx_demands_source_ref
  ON demands(source_reference);
CREATE INDEX IF NOT EXISTS idx_capacities_plant_prod_date
  ON capacities(plant, product, production_date);
CREATE INDEX IF NOT EXISTS idx_allocations_bucket
  ON allocations(plant, product, production_date, id DESC);
CREATE INDEX IF NOT EXISTS idx_audits_plant_review
  ON audits(plant, review_flag, review_status, id DESC);
CREATE INDEX IF NOT EXISTS idx_hist_plant_prod_week
  ON historical_demand(plant, product, week_start);
"""

# Thread-safe in-memory rules cache keyed by DB path
_rules_lock = threading.Lock()
_rules_cache: dict[str, dict[str, float]] = {}

# Optional query instrumentation for performance tests (process-wide, thread-safe across AnyIO workers)
_query_trace_lock = threading.Lock()
_query_trace_active = False
_query_trace_count = 0


def start_query_counter() -> None:
    global _query_trace_active, _query_trace_count
    with _query_trace_lock:
        _query_trace_count = 0
        _query_trace_active = True


def stop_query_counter() -> int:
    global _query_trace_active
    with _query_trace_lock:
        count = _query_trace_count
        _query_trace_active = False
        return count


def _trace_cb(_statement: str) -> None:
    global _query_trace_count
    with _query_trace_lock:
        if _query_trace_active:
            _query_trace_count += 1


def connect(db_path: str | None = None) -> sqlite3.Connection:
    """Open a configured SQLite connection with WAL mode and Row factory."""
    path = db_path or config.DB_PATH
    parent = os.path.dirname(path)
    if parent:
        os.makedirs(parent, exist_ok=True)
    conn = sqlite3.connect(path, timeout=10.0, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA synchronous=NORMAL")
    conn.execute("PRAGMA foreign_keys=ON")
    conn.execute("PRAGMA busy_timeout=5000")
    if _query_trace_active:
        conn.set_trace_callback(_trace_cb)
    return conn


@contextmanager
def get_db(db_path: str | None = None) -> Generator[sqlite3.Connection, None, None]:
    """Context manager yielding a single SQLite connection, closing cleanly."""
    conn = connect(db_path)
    try:
        yield conn
    finally:
        conn.close()


def db_dep() -> Generator[sqlite3.Connection, None, None]:
    """FastAPI dependency providing one SQLite connection per HTTP request."""
    with get_db() as conn:
        yield conn


def invalidate_rules_cache(db_path: str | None = None) -> None:
    path = db_path or config.DB_PATH
    with _rules_lock:
        _rules_cache.pop(path, None)


def get_rules_map(conn: sqlite3.Connection, db_path: str | None = None) -> dict[str, float]:
    """Return all business rules as a cached dict (0 SQL queries on cache hit)."""
    path = db_path or config.DB_PATH
    with _rules_lock:
        cached = _rules_cache.get(path)
        if cached is not None:
            return dict(cached)
    rows = conn.execute("SELECT key, value FROM rules").fetchall()
    mapping = {r["key"]: float(r["value"]) for r in rows}
    with _rules_lock:
        _rules_cache[path] = mapping
    return dict(mapping)


def init_schema(conn: sqlite3.Connection) -> None:
    conn.executescript(SCHEMA)
    conn.commit()
