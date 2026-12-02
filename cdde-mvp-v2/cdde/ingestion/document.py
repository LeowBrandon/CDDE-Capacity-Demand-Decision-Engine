"""Document / OCR demand extraction pipeline (Proposal Sec 12 Use Case 2 & Sec 45).

Accepts uploaded text/PO/schedule documents (.txt, .md, .csv, or OCR-dumped forms),
splits multi-line purchase orders / dispatch notes, extracts each demand candidate
via the AI extraction engine, and queues them for human scheduler validation.
"""

from __future__ import annotations

import re
import sqlite3

from fastapi import HTTPException

from cdde.ai.service import create_intake_from_text
from cdde.schemas import AIExtractIn


def ingest_document_bytes(
    conn: sqlite3.Connection,
    file_bytes: bytes,
    filename: str,
    default_plant: str = "Plant 02",
) -> dict:
    try:
        raw_text = file_bytes.decode("utf-8-sig")
    except UnicodeDecodeError:
        raw_text = file_bytes.decode("latin-1", errors="replace")

    raw_text = raw_text.strip()
    if not raw_text:
        raise HTTPException(400, "Uploaded document contains no readable text")

    # Split multi-order documents on blank lines or numbered PO lines; keep short notes together
    blocks = [b.strip() for b in re.split(r"\n\s*\n+", raw_text) if b.strip()]
    if len(blocks) == 1 and len(raw_text.splitlines()) > 2:
        # Check if each line looks like a separate order line with a quantity
        lines = [ln.strip() for ln in raw_text.splitlines() if ln.strip()]
        qty_lines = [ln for ln in lines if re.search(r"\d+\s*(?:m3|m³|cbm|cubes?)", ln, re.I)]
        if len(qty_lines) >= 2:
            blocks = qty_lines

    items = []
    for block in blocks[:25]:
        res = create_intake_from_text(
            conn,
            AIExtractIn(
                text=block,
                source_type=f"Document OCR ({filename})",
                default_plant=default_plant,
            ),
        )
        items.append(res)

    return {
        "filename": filename,
        "extracted_count": len(items),
        "status": "Pending Human Validation",
        "items": items,
    }
