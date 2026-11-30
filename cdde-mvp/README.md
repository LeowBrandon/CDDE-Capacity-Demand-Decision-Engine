# CDDE — Capacity & Demand Decision Engine (MVP v1.0)

A lightweight decision-support system for building-materials plants (AAC, precast,
ready-mix) that turns constrained-capacity decisions from *"who asks first"* into a
transparent, economically comparable decision — implemented per the proposal
**Capacity Allocation & Integrated Demand Planning** (see the PDF in the repo root).

One demand pool → one capacity view → one transparent economic scoring model →
local decision ownership → measurable business outcomes.

## What the MVP does

| Area | Capability |
|---|---|
| Integrated Demand Register | Internal + external demand in one table, with confidence levels (Firm / Probable / Forecast), filters, add/edit |
| Capacity model | Theoretical − maintenance − downtime − changeover − committed = available, per plant / product / week |
| 12-week planning | Rolling demand-vs-capacity per week with RED/AMBER/GREEN risk and "why is this week red?" drill-down |
| Allocation engine | SciPy MILP optimiser maximises contribution + avoided programme exposure; falls back to greedy scoring |
| Priority score | `0.35·margin + 0.20·urgency + 0.30·programme impact + 0.15·contractual commitment` (weights configurable) |
| Business rules | Six configurable rules from the proposal (sufficient/constrained capacity, critical programme risk, forecast cap, mandatory override reason, extreme-trade-off review) |
| Supervisor workbench | Accept recommendation, or override per demand **with a mandatory reason**; every decision is audited with its economic delta |
| Scenario simulator | Move quantities between demands and see the net value impact **versus the recommendation** |
| Exception center | Only things requiring attention; RED/AMBER with the rule that fired |
| Excel/CSV import | Automatic column mapping, per-row validation, duplicates detection, commit valid rows only |
| AI intake | Rule-based WhatsApp/text extraction → **pending human validation** queue (approve / edit / reject). AI assists data capture only — it never makes allocation decisions |
| KPIs | Pilot outcome table (inventory, lost contribution, programme days, forecast error, escalations) |
| Audit trail | Full decision history: recommended vs actual, value impact, reason, user, review flag |

## Quick start

```bash
cd cdde-mvp
python -m venv .venv && source .venv/bin/activate   # Windows: .venv\Scripts\Activate.ps1
pip install -r requirements.txt
uvicorn app:app --reload
```

Open http://localhost:8000 — seed data for two plants (Plant 02 · AAC Block,
Plant 05 · Ready-Mix) loads automatically, including the proposal's worked example:
Project X (900 m³, RM90/m³, RM161,000 programme exposure) vs higher-margin external
orders on constrained capacity.

### Docker

```bash
docker build -t cdde .
docker run -p 8000:8000 cdde
```

### Tests

```bash
pytest tests/ -v
```

## Architecture

```
Browser (single-page app, static/index.html)
        │ HTTP / JSON
FastAPI app.py
 ├── SQLite (data/cdde.db, auto-created & seeded)
 ├── SciPy MILP optimiser  (proposal recommends OR-Tools for production;
 │                          the MVP keeps the dependency footprint small)
 └── rule-based AI extractor + pandas Excel/CSV import
```

Design principles carried over from the proposal:

- **Does not replace the ERP** — sits above existing information.
- **No imposed transfer pricing** — the engine makes trade-offs visible, decisions stay local.
- **Human in control** — the system recommends; the supervisor accepts or overrides with a reason.
- **AI assists capture, never decides** — every AI-extracted demand requires human validation.
- **Exceptions, not administration** — screens focus attention where a decision is needed.

## API overview

```
GET  /api/meta                       plants, products, confidence weights
GET  /api/dashboard/today            current-week KPIs + recommendation + exceptions
GET  /api/dashboard/12-week          rolling demand vs capacity per product/week
GET/POST /api/demands                list (filters) / create
PUT  /api/demands/{id}               update
GET  /api/capacity                   capacity buckets (available = theoretical − losses)
POST /api/allocation/run             run optimiser for a bucket, persist recommendation
GET  /api/allocation/recommendation  latest recommendation
POST /api/allocation/approve         accept full recommendation
POST /api/allocation/override        supervisor override (reason required → audit, Rule 6 review)
POST /api/scenario/run               what-if allocation, compared vs recommendation
GET  /api/exceptions                 rule-engine output (RED/AMBER)
GET  /api/audit                      decision audit trail
GET  /api/kpis                       pilot KPI table
GET/PUT /api/rules                   configurable weights & thresholds
POST /api/import/preview             upload Excel/CSV → mapped + validated rows
POST /api/import/commit              import valid rows
POST /api/ai/extract                 text → structured demand proposal
GET  /api/ai/intake                  extraction queue
POST /api/ai/intake/{id}/review      approve / edit / reject
POST /api/reset                      restore seed data
```

## Seed scenario (from the proposal)

Plant 02 has 1,950 m³ available. Demand: External A 800 m³ @ RM120, External B
700 m³ @ RM140, Project X 900 m³ @ RM90 + RM161k programme exposure, Project Y
600 m³ @ RM105 + RM40k exposure. A margin-only view takes B and A; CDDE instead
recommends **Project X 900 + External B 450 + …**, protecting RM161k of programme
exposure — then lets the supervisor test alternatives in the Scenario Simulator and
see the value delta in ringgit.

## Production roadmap (per proposal)

OR-Tools solver · PostgreSQL · React + TypeScript frontend · LLM-based extraction
behind the same human-validation workflow · forecasting module · JWT / Entra ID auth ·
Docker deployment.
