# CDDE — Capacity & Demand Decision Engine (MVP v2.0)

**CDDE MVP v2.0** is the second-generation, modular, production-structured evolution of the **Capacity & Demand Decision Engine** described in `Capacity Allocation & Integrated Demand Planning.pdf`.

> **Core philosophy:** One demand pool → one capacity view → one transparent economic optimisation model → local decision ownership → measurable business outcomes.

## What Changed from MVP v1.0 → MVP v2.0

| Dimension | MVP v1.0 (`cdde-mvp/`) | MVP v2.0 (`cdde-mvp-v2/`) |
|---|---|---|
| **Backend Architecture** | Single 1,195-line monolithic `app.py` | 11 domain-driven packages under `cdde/` (`auth`, `demand`, `capacity`, `allocation`, `scenario`, `forecasting`, `exceptions`, `ingestion`, `ai`, `audit`, `dashboard`) |
| **Optimisation Engine** | Continuous LP (`integrality=0`), 1 constraint, double-weighted `cw²` bug, Rule 4 not enforced | **3-tier Exact MILP** (`OR-Tools SCIP` → `SciPy HiGHS` → zero-dep `Built-in Exact Branch-and-Bound + Edmonds Laminar Polymatroid LP`): enforces **Rule 4 Forecast Cap**, **min batch size**, **min contractual commitment**, **proportional vs critical-path threshold step protection**, and computes **marginal capacity shadow price (RM/m³)** |
| **Priority Scoring** | Hard RM100/m³ cap flattened RM105–RM140 into identical scores; no explainability | Calibrated configurable scale (`margin_scale_rm = 200`), explicit `operational_penalty`, per-order **"Why?" Explainability Drawer** |
| **Multi-Product Support** | Ignored `product` in bucket lookup; seeded 1 product/plant | Full `(plant, product, production_date)` isolation across **2 plants × 4 product lines** (`AAC Block`, `AAC Panel`, `Ready-Mix`, `Precast Beam`) + `stock_on_hand` |
| **Database & Performance** | 6+ connections & 100+ queries on `/dashboard/today`; 36+ N+1 queries on 12-week; write-on-GET lock; zero indexes | **SQLite WAL mode**, **7 composite indexes**, 1 connection/request, **in-memory rules cache**, read-only GETs: **12-week = 2 SQL queries (4.9 ms)**, **Command Center = 11 SQL queries (8.5 ms)**, **MILP solve = 0.05 ms** |
| **Governance & RBAC** | No auth/roles; double-commit on repeated Accept; no Audit on Accept; stuck Rule 6 flags | **Stateless HMAC-SHA256 JWT + 4 Proposal Roles** (Scheduler, Supervisor, Commercial Rep, Cross-Functional Review), **idempotent Accept + Audit + Committed sync**, capacity-guarded Override, **Rule 6 Review Resolution (Approve / Revert / Escalate)** |
| **Forecasting** | Not implemented | **Baseline Seasonal EWMA + Pipeline Blend** with **80% / 95% confidence intervals**, WAPE/MAPE accuracy tracking, and abnormal demand spike alerts |
| **Excel / CSV & OCR** | Required 150 MB `pandas`; dropped `latest_date`; ignored missing columns; broken sample CSV | **Zero-bloat native `.csv` + `.xlsx` parser** (stdlib `zipfile` + XML, Excel serial dates), 3-way duplicate detection (DB ID, intra-file, semantic), plus `POST /api/import/document` OCR intake |
| **AI Extraction** | Substring `"rm"` bug misclassified `"firm"`/`"RM120"` as Ready-Mix; hardcoded `Plant 02` | Word-boundary NLP + **per-field confidence scores** + **ambiguity disambiguation candidates** (Proposal Sec 43) + duplicate warning + optional OpenAI-compatible LLM hook |
| **Frontend UI** | Single 549-line HTML, `alert()`/`confirm()`, no charts, wrong `RM` formatting on m³/% exceptions | Modular HTML/CSS/ES-modules (`api.js`, `charts.js`, `state.js`, `app.js`), **4 zero-dependency offline SVG charts**, non-blocking toasts, Explainability Drawer, inline Capacity & KPI editors, 11 operational views |

## Quick Start

```bash
cd cdde-mvp-v2
python3 -m venv .venv && source .venv/bin/activate   # Windows: .venv\Scripts\Activate.ps1
pip install -r requirements.txt
uvicorn app:app --reload
```

Open **http://localhost:8000**.

### Optional Production Upgrades (Auto-Detected)
Install `requirements-optional.txt` to enable Google OR-Tools SCIP or SciPy HiGHS automatically (the built-in exact MILP solver runs identically out of the box with zero heavy dependencies):

```bash
pip install -r requirements-optional.txt
```

### Docker

```bash
docker build -t cdde-v2 .
docker run -p 8000:8000 cdde-v2
```

### Tests & Linting

```bash
pytest tests/ -v
ruff check .
```

## Measured Performance Benchmarks (SQLite WAL, Built-in Exact MILP)

| Endpoint | Latency | SQL Queries | Notes |
|---|---:|---:|---|
| `GET /api/meta` | ~3.7 ms | 3 | Cached rules, 1 connection |
| `GET /api/dashboard/12-week` | ~4.9 ms | 2 | Down from 36+ N+1 queries in v1.0 (**18x reduction**) |
| `GET /api/dashboard/today` | ~8.5 ms | 11 | Strictly read-only, down from 100+ queries & 6 connections |
| `GET /api/forecast` | ~6.5 ms | 3 | 12-week seasonal baseline + 80%/95% CIs + spike detection |
| `GET /api/exceptions` | ~7.6 ms | 9 | Rules 2, 3, 4, 6 + forecast spikes with typed units |
| `POST /api/allocation/run` (worked example) | ~0.05 ms solve | 11 | Exact global MILP optimum (`RM 415,000`) |
| 60-demand stress MILP (threshold + min-batch + Rule 4) | < 5 ms solve | — | Proven global optimality via Branch-and-Bound |

## Architecture

```
cdde-mvp-v2/
├── app.py                     # ASGI entry point + timing middleware
├── cdde/
│   ├── config.py              # Env config & dynamic planning week
│   ├── db.py                  # SQLite WAL, 7 composite indexes, cached rules
│   ├── seed.py                # 2 plants, 4 products, 8-wk history, Proposal worked example
│   ├── schemas.py             # Strict Pydantic v2 models & cross-field validators
│   ├── auth/                  # HMAC-SHA256 JWT + 4-role RBAC
│   ├── demand/                # Repository + CRUD + semantic duplicate check + CSV export
│   ├── capacity/              # Usable capacity + stock_on_hand + 2-query 12-week rollup
│   ├── allocation/            # Calibrated scoring, constraints, 3-tier MILP, approval/override/review
│   ├── scenario/              # What-if simulator, 3 instant presets, history
│   ├── forecasting/           # Seasonal EWMA + pipeline blend + 80%/95% CIs + spikes
│   ├── exceptions/            # Strict Rules 2-6 + typed units + resolvable Rule 6 queue
│   ├── ingestion/             # Native CSV/XLSX parser + Document OCR intake
│   ├── ai/                    # Word-boundary NLP + per-field confidence + optional LLM hook
│   ├── audit/                 # Immutable audit trail, override analytics, live KPI valuation
│   └── dashboard/             # Read-only Command Center, meta, health, rules, full reset
├── static/
│   ├── index.html             # Semantic 11-view SPA shell
│   ├── css/styles.css         # Industrial-precision design system
│   └── js/                    # api.js, charts.js (offline SVG), state.js, app.js
├── samples/                   # Valid sample_import.csv, sample_import.xlsx, sample_po_document.txt
└── tests/                     # 23 unit, API, MILP optimality, ingestion, AI & performance tests
```

## Demo Governance Accounts

Password for all demo accounts is `cdde2026` (or use the 1-click **Role** dropdown in the top header):
- `supervisor` — Plant Supervisor / Manager (runs optimiser, accepts/overrides allocations, runs scenarios)
- `scheduler` — Plant Scheduler (manages demand register, capacity calendar, imports, AI validation)
- `commercial` — Project / Commercial Rep (validates project criticality & demand terms)
- `committee` — Cross-Functional Allocation Review Chair (approves/reverts/escalates Rule 6 extreme trade-offs)
