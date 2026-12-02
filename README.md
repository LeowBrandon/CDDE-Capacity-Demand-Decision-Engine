# CDDE — Capacity & Demand Decision Engine

This repository contains the proposal, comprehensive evaluation report, and working software generations for the **Capacity & Demand Decision Engine (CDDE)**: a 12-week decision-support solution for building materials plants that turns constrained-capacity allocation from *"who asks first"* into a transparent, economically comparable Group decision.

## Repository Contents

| Item | Description |
|---|---|
| `Capacity Allocation & Integrated Demand Planning.pdf` | Full 118-page proposal (business case, allocation method, governance, architecture, 12-week plan, prototype notes) |
| **`cdde-mvp-v2/`** | **CDDE MVP v2.0 (Latest Recommended)** — Modular FastAPI + SQLite WAL + 3-tier exact MILP (OR-Tools / SciPy / Built-in B&B) + Forecasting + RBAC Governance + 11-view SPA with offline SVG charts. See [`cdde-mvp-v2/README.md`](cdde-mvp-v2/README.md) |
| `docs/EVALUATION_REPORT.md` | Deep evaluation of the proposal PDF, Prototype v0.1, MVP v1.0, and MVP v2.0 engineering upgrades & measured benchmarks |
| `cdde-mvp/` | Earlier **MVP v1.0** (monolithic FastAPI + SciPy LP), preserved for side-by-side comparison |
| `cdde_prototype/` | Earliest **v0.1 prototype**, preserved for reference (also archived in `cdde_prototype.zip`) |

## Quick Start (MVP v2.0 — Recommended)

```bash
cd cdde-mvp-v2
python3 -m venv .venv && source .venv/bin/activate   # Windows: .venv\Scripts\Activate.ps1
pip install -r requirements.txt
uvicorn app:app --reload
```

Open **http://localhost:8000**. Seed data loads automatically across **2 plants × 4 product lines** (`Plant 02: AAC Block & AAC Panel`, `Plant 05: Ready-Mix & Precast Beam`), including 8 weeks of historical demand and the proposal's worked example: Project X (900 m³, RM90/m³, RM161,000 programme exposure) & Project Y (600 m³, RM105/m³, RM40,000 exposure) competing with higher-margin external orders for 2,000 m³ constrained capacity.

## What MVP v2.0 Demonstrates

1. **One demand pool** — Internal & external demand in a single register with Firm / Probable / Forecast weighting (100% / 70% / 30%), `latest_date` deferral slack, CSV/XLSX import, and 3-way duplicate detection.
2. **One capacity view** — `Theoretical − Maintenance − Downtime − Changeover − Committed + Finished Stock = Available`, isolated per `(plant, product, week)` across a 12-week rolling chart.
3. **Exact constrained MILP optimisation** — 3-tier solver (`OR-Tools SCIP` → `SciPy HiGHS` → zero-dep built-in exact Branch-and-Bound MILP) enforcing Rule 4 Forecast cap, minimum batch sizes, minimum contractual commitments, proportional vs critical-path step-threshold delay protection, marginal capacity shadow price, and a **"Why?" Explainability Drawer**.
4. **Local decision ownership & governance** — 4 proposal roles (JWT RBAC), idempotent acceptance into audit & committed capacity, mandatory Rule 5 override reasons, and Rule 6 Cross-Functional Review resolution (`Approve` / `Revert` / `Escalated`).
5. **What-if scenarios, forecasting & measurable outcomes** — Interactive scenario sliders with 3 instant presets (`CDDE Optimal RM 415k` vs `Scenario B RM 388k` vs `Margin-Only RM 280k`), seasonal EWMA baseline forecast with 80%/95% confidence intervals, and live annualised Pilot Economic Value KPI calculator.
6. **AI where it belongs** — WhatsApp/text & Document/OCR extraction with per-field confidence scores and disambiguation candidates (Proposal Sec 43) queued for human validation — AI assists capture only and never makes allocation decisions.

## Tests & Quality Checks (MVP v2.0)

```bash
cd cdde-mvp-v2
pytest tests/ -v
ruff check .
```
