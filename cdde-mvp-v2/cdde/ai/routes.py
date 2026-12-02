"""AI Intake REST routes."""

from __future__ import annotations

import sqlite3

from fastapi import APIRouter, Depends

from cdde.ai.service import create_intake_from_text, list_intake_queue, review_intake_item
from cdde.auth.security import require_permission
from cdde.db import db_dep
from cdde.schemas import AIExtractIn, AIReviewIn

router = APIRouter(prefix="/api/ai", tags=["ai"])


@router.post("/extract")
def extract(body: AIExtractIn, conn: sqlite3.Connection = Depends(db_dep)):
    return create_intake_from_text(conn, body)


@router.get("/intake")
def intake_list(
    status: str | None = None,
    limit: int = 50,
    conn: sqlite3.Connection = Depends(db_dep),
):
    return list_intake_queue(conn, status=status, limit=limit)


@router.post("/intake/{intake_id}/review")
def review(
    intake_id: int,
    body: AIReviewIn,
    conn: sqlite3.Connection = Depends(db_dep),
    actor: dict = Depends(require_permission("ai:review")),
):
    return review_intake_item(conn, intake_id, body, actor=actor)
