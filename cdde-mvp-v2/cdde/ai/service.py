"""AI intake queue persistence and human-in-the-loop validation service."""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime

from fastapi import HTTPException

from cdde.ai.extractor import extract_demand_from_text
from cdde.demand.repository import find_semantic_duplicates, insert_demand_record
from cdde.demand.service import validate_plant_and_product
from cdde.schemas import AIExtractIn, AIReviewIn, DemandIn


def create_intake_from_text(conn: sqlite3.Connection, body: AIExtractIn) -> dict:
    res = extract_demand_from_text(
        body.text,
        source_type=body.source_type,
        default_plant=body.default_plant,
    )
    ext = res["extracted"]
    dups = find_semantic_duplicates(
        conn,
        plant=ext["plant"],
        product=ext["product"],
        name=ext.get("project") or ext.get("customer") or ext.get("name", ""),
        required_date=ext["required_date"],
        quantity=float(ext["quantity"] or 0),
    )
    dup_msg = (
        f"Possible duplicate of {dups[0]['demand_id']} ({dups[0]['name']})"
        if dups
        else ""
    )

    cur = conn.execute(
        """INSERT INTO ai_intake(
            timestamp, source_type, raw_text, extracted_json,
            field_confidence_json, candidates_json, duplicate_warning,
            confidence, status
        ) VALUES(?,?,?,?,?,?,?,?,?)""",
        (
            datetime.now().isoformat(),
            body.source_type,
            body.text.strip(),
            json.dumps(ext),
            json.dumps(res["field_confidence"]),
            json.dumps(res["candidates"]),
            dup_msg,
            res["confidence"],
            "Pending Review",
        ),
    )
    conn.commit()
    return {
        "id": cur.lastrowid,
        "engine": res["engine"],
        "extracted": ext,
        "field_confidence": res["field_confidence"],
        "candidates": res["candidates"],
        "review_flags": res["review_flags"],
        "duplicate_warning": dup_msg,
        "confidence": res["confidence"],
        "status": "Pending Review",
    }


def list_intake_queue(conn: sqlite3.Connection, status: str | None = None, limit: int = 50) -> list[dict]:
    if status:
        rows = conn.execute(
            "SELECT * FROM ai_intake WHERE status=? ORDER BY id DESC LIMIT ?",
            (status, limit),
        ).fetchall()
    else:
        rows = conn.execute("SELECT * FROM ai_intake ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
    out = []
    for r in rows:
        d = dict(r)
        d["extracted"] = json.loads(d.pop("extracted_json") or "{}")
        d["field_confidence"] = json.loads(d.pop("field_confidence_json") or "{}")
        d["candidates"] = json.loads(d.pop("candidates_json") or "{}")
        out.append(d)
    return out


def review_intake_item(
    conn: sqlite3.Connection,
    intake_id: int,
    body: AIReviewIn,
    actor: dict,
) -> dict:
    row = conn.execute("SELECT * FROM ai_intake WHERE id=?", (intake_id,)).fetchone()
    if row is None:
        raise HTTPException(404, f"AI intake record #{intake_id} not found")
    if row["status"] != "Pending Review":
        raise HTTPException(400, f"Intake record #{intake_id} is already '{row['status']}'")

    reviewer = body.user or actor["username"]
    if body.action == "reject":
        conn.execute(
            "UPDATE ai_intake SET status='Rejected', reviewed_by=? WHERE id=?",
            (reviewer, intake_id),
        )
        conn.commit()
        return {"ok": True, "status": "Rejected", "id": intake_id}

    extracted = json.loads(row["extracted_json"])
    if body.edits:
        for k, v in body.edits.items():
            if v is not None:
                extracted[k] = v

    qty = float(extracted.get("quantity") or 0)
    if qty <= 0:
        raise HTTPException(400, "Quantity must be > 0 before approving into Demand Register")

    demand_type = extracted.get("demand_type", "Internal")
    if demand_type not in ("Internal", "External"):
        demand_type = "Internal" if extracted.get("project") else "External"

    plant = extracted.get("plant", "Plant 02")
    product = extracted.get("product", "AAC Block")
    validate_plant_and_product(conn, plant, product)

    proj = str(extracted.get("project") or "")
    cust = str(extracted.get("customer") or "")
    if demand_type == "Internal" and not proj:
        proj = cust or str(extracted.get("name") or "Validated Project")
    if demand_type == "External" and not cust:
        cust = proj or str(extracted.get("name") or "Validated Customer")

    prog_days = float(extracted.get("programme_days") or 0)
    prog_cost = float(extracted.get("programme_cost_per_day") or (18000.0 if prog_days > 0 else 0.0))

    d = DemandIn(
        demand_type=demand_type,
        customer_name=cust if demand_type == "External" else "",
        project_name=proj if demand_type == "Internal" else "",
        plant=plant,
        product=product,
        quantity=qty,
        required_date=str(extracted["required_date"]),
        latest_date=extracted.get("latest_date") or None,
        margin_per_unit=float(extracted.get("margin_per_unit") or 0),
        programme_days=prog_days,
        programme_cost_per_day=prog_cost,
        urgency_score=90.0 if extracted.get("urgency") == "high" else 60.0,
        confidence=extracted.get("confidence", "Probable"),
        source_type=f"AI / {row['source_type']}",
        source_reference=f"ai-intake-{intake_id}",
    )
    did = insert_demand_record(conn, d, source_ref=f"ai-intake-{intake_id}")
    conn.execute(
        "UPDATE ai_intake SET status='Approved', reviewed_by=?, demand_id=?, extracted_json=? WHERE id=?",
        (reviewer, did, json.dumps(extracted), intake_id),
    )
    conn.commit()
    return {"ok": True, "status": "Approved", "id": intake_id, "demand_id": did}
