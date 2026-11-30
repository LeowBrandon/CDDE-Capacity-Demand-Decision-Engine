# CDDE — Capacity & Demand Decision Engine

This repository contains the proposal and working software for the **Capacity &
Demand Decision Engine (CDDE)**: a 12-week decision-support solution for building
materials plants that turns constrained-capacity allocation from *"who asks first"*
into a transparent, economically comparable decision.

## Repository contents

| Item | Description |
|---|---|
| `Capacity Allocation & Integrated Demand Planning.pdf` | The full proposal (problem, allocation method, governance, architecture, 12-week plan) |
| `cdde-mvp/` | **CDDE MVP v1.0** — the main working application (FastAPI + SQLite + MILP optimiser + single-page UI). See `cdde-mvp/README.md` |
| `cdde_prototype/` | Earlier v0.1 prototype, kept for reference (also available as `cdde_prototype.zip`) |

## Quick start (MVP)

```bash
cd cdde-mvp
python -m venv .venv && source .venv/bin/activate   # Windows: .venv\Scripts\Activate.ps1
pip install -r requirements.txt
uvicorn app:app --reload
```

Open http://localhost:8000. Seed data for two plants loads automatically,
including the proposal's worked example: Project X (900 m³, RM90/m³,
RM161,000 programme exposure) competing with higher-margin external orders for
constrained capacity.

## What the MVP demonstrates

1. **One demand pool** — internal and external demand in a single register, with
   Firm / Probable / Forecast confidence weighting (100% / 70% / 30%).
2. **One capacity view** — theoretical minus maintenance, downtime, changeover and
   committed orders, per plant / product / week, with a 12-week rolling outlook.
3. **One transparent scoring model** — MILP optimisation maximises contribution plus
   avoided programme exposure; the priority score shows *why* each order ranks.
4. **Local decision ownership** — the supervisor accepts the recommendation or
   overrides it **with a mandatory reason**; extreme value impacts trigger a
   cross-functional review. Every decision lands in an audit trail.
5. **Measurable outcomes** — scenario simulator shows the ringgit delta of any
   what-if allocation versus the recommendation; KPI table tracks pilot outcomes.
6. **AI where it belongs** — WhatsApp/text extraction proposes demand records that a
   human must validate; AI never makes allocation decisions.

## Tests

```bash
cd cdde-mvp && pytest tests/ -v
```
