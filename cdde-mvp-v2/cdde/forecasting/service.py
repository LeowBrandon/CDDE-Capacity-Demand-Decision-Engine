"""Baseline demand forecasting with seasonality, confidence intervals, and spike detection.

Implements Proposal Section 44 directly without heavy ML dependencies:
  Baseline Forecast = Blend(Historical Seasonal Baseline, Firm + Weighted Probable + Forecast)
  Confidence Intervals = Forecast +/- z * sigma_error * sqrt(horizon_decay)
  Accuracy Tracking = WAPE & MAPE computed on 8-week historical actuals vs forecasts
  Anomaly Detection = flags weeks where registered planning demand spikes > forecast_spike_pct%
"""

from __future__ import annotations

import math
import sqlite3

from cdde.capacity.service import rolling_12_week
from cdde.db import get_rules_map


def compute_forecast(
    conn: sqlite3.Connection,
    plant: str = "Plant 02",
    product: str | None = None,
    precomputed_rolling: dict | None = None,
) -> dict:
    rules = get_rules_map(conn)
    spike_pct = rules.get("forecast_spike_pct", 25.0)

    # Resolve default product if omitted
    if not product:
        row = conn.execute(
            "SELECT DISTINCT product FROM capacities WHERE plant=? ORDER BY product LIMIT 1",
            (plant,),
        ).fetchone()
        product = row["product"] if row else "AAC Block"

    hist_rows = conn.execute(
        """SELECT * FROM historical_demand
           WHERE plant=? AND product=?
           ORDER BY week_start ASC""",
        (plant, product),
    ).fetchall()

    if precomputed_rolling is not None:
        weeks = [w for w in precomputed_rolling["weeks"] if w["product"] == product]
    else:
        rolling = rolling_12_week(conn, plant=plant, product=product)
        weeks = rolling["weeks"]

    # Historical accuracy & trend estimation
    actuals = [float(r["actual_qty"]) for r in hist_rows]
    forecasts = [float(r["forecast_qty"]) for r in hist_rows]
    seasonality = [float(r["seasonality_idx"]) for r in hist_rows] or [1.0]

    if actuals:
        mean_actual = sum(actuals) / len(actuals)
        # Recent 4-week exponentially weighted moving average for trend responsiveness
        weights = [0.65 ** (len(actuals) - 1 - i) for i in range(len(actuals))]
        ewma = sum(a * w for a, w in zip(actuals, weights)) / sum(weights)

        abs_errors = [abs(a - f) for a, f in zip(actuals, forecasts)]
        pct_errors = [abs(a - f) / max(a, 1.0) * 100.0 for a, f in zip(actuals, forecasts)]
        wape = (sum(abs_errors) / max(sum(actuals), 1.0)) * 100.0
        mape = sum(pct_errors) / len(pct_errors)

        residuals = [a - f for a, f in zip(actuals, forecasts)]
        mean_res = sum(residuals) / len(residuals)
        var_res = sum((r - mean_res) ** 2 for r in residuals) / max(len(residuals) - 1, 1)
        sigma = max(math.sqrt(var_res), mean_actual * 0.06)
    else:
        mean_actual = 2500.0
        ewma = 2500.0
        wape = 0.0
        mape = 0.0
        sigma = 250.0

    # Project 12 weeks forward combining registered pipeline + seasonal baseline
    # Near-term weeks (W1-W2) lean heavily on firm/probable register; outer weeks lean on seasonal baseline
    projections = []
    anomalies = []
    for idx, w in enumerate(weeks):
        seas_idx = seasonality[idx % len(seasonality)]
        seasonal_baseline = ewma * seas_idx
        pipeline_demand = float(w["planning"])
        firm_demand = float(w["firm"])

        # Smooth blend weight: near-term weeks have high order visibility; outer weeks rely more on seasonal history
        pipeline_weight = max(0.25, 0.85 - 0.06 * idx)
        if pipeline_demand <= 0:
            point_forecast = seasonal_baseline
        else:
            # Forecast cannot fall below already-committed Firm demand
            blended = pipeline_weight * pipeline_demand + (1.0 - pipeline_weight) * seasonal_baseline
            point_forecast = max(firm_demand, blended)

        # Uncertainty widens gently with horizon
        horizon_sigma = sigma * math.sqrt(1.0 + 0.12 * idx)
        ci80_low = max(firm_demand, point_forecast - 1.28 * horizon_sigma)
        ci80_high = point_forecast + 1.28 * horizon_sigma
        ci95_low = max(firm_demand, point_forecast - 1.96 * horizon_sigma)
        ci95_high = point_forecast + 1.96 * horizon_sigma

        # Anomaly / spike check: compare pipeline demand vs seasonal baseline (when pipeline exists)
        spike_ratio_pct = (
            ((pipeline_demand - seasonal_baseline) / max(seasonal_baseline, 1.0)) * 100.0
            if pipeline_demand > 0
            else 0.0
        )
        is_spike = pipeline_demand > 0 and spike_ratio_pct >= spike_pct
        exceeds_capacity = point_forecast > float(w["available"])

        if is_spike:
            anomalies.append(
                {
                    "week": w["week"],
                    "product": product,
                    "pipeline_demand": round(pipeline_demand, 1),
                    "seasonal_baseline": round(seasonal_baseline, 1),
                    "spike_pct": round(spike_ratio_pct, 1),
                    "detail": (
                        f"Week {w['week']} planning demand ({pipeline_demand:,.0f} m3) is "
                        f"+{spike_ratio_pct:.0f}% above seasonal baseline ({seasonal_baseline:,.0f} m3)"
                    ),
                }
            )

        projections.append(
            {
                "week_index": idx + 1,
                "week": w["week"],
                "available_capacity": float(w["available"]),
                "firm_demand": round(firm_demand, 1),
                "registered_planning": round(pipeline_demand, 1),
                "seasonal_baseline": round(seasonal_baseline, 1),
                "seasonality_idx": round(seas_idx, 3),
                "forecast": round(point_forecast, 1),
                "ci80_low": round(ci80_low, 1),
                "ci80_high": round(ci80_high, 1),
                "ci95_low": round(ci95_low, 1),
                "ci95_high": round(ci95_high, 1),
                "spike_pct": round(spike_ratio_pct, 1),
                "is_spike": is_spike,
                "exceeds_capacity": exceeds_capacity,
            }
        )

    return {
        "plant": plant,
        "product": product,
        "method": "Hybrid Seasonal EWMA + Pipeline Blend (Proposal Sec 44 Baseline)",
        "history": [dict(r) for r in hist_rows],
        "accuracy": {
            "weeks_measured": len(actuals),
            "mean_actual_m3": round(mean_actual, 1),
            "ewma_baseline_m3": round(ewma, 1),
            "wape_pct": round(wape, 1),
            "mape_pct": round(mape, 1),
            "residual_sigma_m3": round(sigma, 1),
        },
        "projections": projections,
        "anomalies": anomalies,
    }
