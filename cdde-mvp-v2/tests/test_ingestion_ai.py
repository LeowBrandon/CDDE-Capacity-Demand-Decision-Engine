"""Tests for CSV/XLSX ingestion, 3-way duplicate detection, AI extraction regressions, and Document OCR."""

from __future__ import annotations

import io
from datetime import date, timedelta

from conftest import build_xlsx_bytes


def test_csv_import_preserves_latest_date_and_detects_3way_duplicates(client):
    today = date.today()
    d1 = today.isoformat()
    d2 = (today + timedelta(days=3)).isoformat()
    csv_text = (
        "Demand ID,Type,Customer,Project,Plant,Product,Qty,Required Date,Latest Date,Margin,Status\n"
        f"NEW-01,External,Delta Co,,Plant 02,AAC Block,250,{d1},{d2},125,Firm\n"
        f"NEW-01,External,Delta Dup,,Plant 02,AAC Block,250,{d1},{d2},125,Firm\n"  # intra-file ID dup
        f"NEW-02,External,BadQty,,Plant 02,AAC Block,0,{d1},,110,Firm\n"  # qty <= 0
        f"EXT-A01,External,Existing,,Plant 02,AAC Block,800,{d1},,120,Firm\n"  # DB ID dup
    )
    r = client.post(
        "/api/import/preview",
        files={"file": ("batch.csv", io.BytesIO(csv_text.encode()), "text/csv")},
    )
    assert r.status_code == 200
    body = r.json()
    assert body["total"] == 4
    assert body["valid"] == 1
    assert body["invalid"] == 3
    assert body["rows"][0]["latest_date"] == d2

    commit = client.post("/api/import/commit", json={"rows": body["rows"]})
    assert commit.status_code == 200
    assert commit.json()["imported"] == 1
    saved = client.get("/api/demands/NEW-01").json()
    assert saved["latest_date"] == d2

    # Re-uploading same CSV must now flag NEW-01 as DB duplicate!
    r_again = client.post(
        "/api/import/preview",
        files={"file": ("batch.csv", io.BytesIO(csv_text.encode()), "text/csv")},
    )
    assert r_again.json()["valid"] == 0


def test_native_xlsx_import_with_excel_serial_date(client):
    """Verify real .xlsx parsing works without pandas or openpyxl, including Excel serial dates!"""
    # Excel serial 46360 => 2026-12-04
    xlsx_bytes = build_xlsx_bytes(
        ["Demand ID", "Type", "Project", "Plant", "Product", "Qty", "Required Date", "Margin", "Confidence"],
        [
            ["XLS-01", "Internal", "Tower Omega", "Plant 02", "AAC Panel", 320, 46360, 165, "Firm"],
        ],
    )
    r = client.post(
        "/api/import/excel",
        files={"file": ("forecast.xlsx", io.BytesIO(xlsx_bytes), "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")},
    )
    assert r.status_code == 200
    body = r.json()
    assert body["valid"] == 1
    assert body["rows"][0]["required_date"] == "2026-12-04"
    assert body["rows"][0]["product"] == "AAC Panel"


def test_ai_extractor_fixes_rm_and_block_bugs_and_returns_field_confidence(client):
    """Regression test: 'firm' and 'RM120' must NOT misclassify AAC Block as Ready-Mix!"""
    r = client.post(
        "/api/ai/extract",
        json={
            "text": "Confirmed firm order: 450 cubes AAC Block for Tower K at RM120/m3 by Friday.",
            "default_plant": "Plant 02",
        },
    )
    assert r.status_code == 200
    body = r.json()
    assert body["extracted"]["product"] == "AAC Block"  # v1.0 misclassified this as Ready-Mix because 'rm' in 'firm' & 'rm120'!
    assert body["extracted"]["quantity"] == 450.0
    assert body["extracted"]["margin_per_unit"] == 120.0
    assert body["extracted"]["confidence"] == "Firm"
    assert body["field_confidence"]["quantity"] >= 0.95
    assert body["field_confidence"]["product"] >= 0.90


def test_ai_extractor_flags_ambiguous_product_and_supports_plant_selection_on_review(client):
    """Proposal Sec 43: 'Block C' without material word must return product candidates & low product confidence."""
    r = client.post(
        "/api/ai/extract",
        json={
            "text": "Need another 450 cubes for Block C by Friday. Site is now pushing the programme.",
            "default_plant": "Plant 02",
        },
    )
    assert r.status_code == 200
    body = r.json()
    assert body["extracted"]["project"] == "Block C"
    assert body["extracted"]["quantity"] == 450.0
    assert body["field_confidence"]["product"] < 0.80
    assert "AAC Panel" in body["candidates"]["product"]
    assert len(body["review_flags"]) >= 1

    # Human validates and explicitly assigns to Plant 05 / Ready-Mix
    rid = body["id"]
    rev = client.post(
        f"/api/ai/intake/{rid}/review",
        json={
            "action": "edit",
            "user": "scheduler-test",
            "edits": {"plant": "Plant 05", "product": "Ready-Mix", "quantity": 450},
        },
    )
    assert rev.status_code == 200
    did = rev.json()["demand_id"]
    created = client.get(f"/api/demands/{did}").json()
    assert created["plant"] == "Plant 05"
    assert created["product"] == "Ready-Mix"


def test_document_ocr_intake_extracts_multiple_po_blocks(client):
    doc_text = (
        "PO #101 - Need 300 m3 AAC Block for Tower North by Friday.\n\n"
        "PO #102 - Require 500 cbm Ready-Mix for Penang Bridge at Plant 05 by next week."
    )
    r = client.post(
        "/api/import/document",
        files={"file": ("po_batch.txt", io.BytesIO(doc_text.encode()), "text/plain")},
    )
    assert r.status_code == 200
    body = r.json()
    assert body["extracted_count"] == 2
    assert body["items"][0]["extracted"]["quantity"] == 300.0
    assert body["items"][1]["extracted"]["plant"] == "Plant 05"
    assert body["items"][1]["extracted"]["product"] == "Ready-Mix"
