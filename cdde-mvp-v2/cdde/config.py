"""Application configuration for CDDE MVP v2.0."""

from __future__ import annotations

import os
from datetime import date, timedelta
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = BASE_DIR / "data"
DEFAULT_DB_PATH = str(DATA_DIR / "cdde_v2.db")

# Runtime-configurable via environment variables
DB_PATH: str = os.environ.get("CDDE_DB_PATH", DEFAULT_DB_PATH)
JWT_SECRET: str = os.environ.get("CDDE_JWT_SECRET", "cdde-v2-dev-secret-change-in-prod")
JWT_TTL_SECONDS: int = int(os.environ.get("CDDE_JWT_TTL_SECONDS", "28800"))  # 8 hours

# Optional LLM extraction hook (disabled by default — works 100% offline)
LLM_API_KEY: str = os.environ.get("CDDE_LLM_API_KEY", "")
LLM_BASE_URL: str = os.environ.get("CDDE_LLM_BASE_URL", "")
LLM_MODEL: str = os.environ.get("CDDE_LLM_MODEL", "gpt-4o-mini")


def current_week_start(ref: date | None = None) -> date:
    """Return the Monday starting the ISO planning week for `ref` (or today)."""
    d = ref or date.today()
    return d - timedelta(days=d.weekday())
