"""Excel, CSV, and Document/OCR import REST routes."""

from __future__ import annotations

import sqlite3

from fastapi import APIRouter, Depends, File, UploadFile

from cdde.auth.security import require_permission
from cdde.db import db_dep
from cdde.ingestion.document import ingest_document_bytes
from cdde.ingestion.excel import commit_import_rows, parse_import_file
from cdde.schemas import ImportCommitIn

router = APIRouter(prefix="/api/import", tags=["import"])


@router.post("/preview")
async def preview_import(
    file: UploadFile = File(...),
    conn: sqlite3.Connection = Depends(db_dep),
):
    content = await file.read()
    return parse_import_file(conn, content, file.filename or "upload.csv")


@router.post("/excel")
async def import_excel_alias(
    file: UploadFile = File(...),
    conn: sqlite3.Connection = Depends(db_dep),
):
    """Proposal Section 45 route alias for Excel/CSV preview & validation."""
    content = await file.read()
    return parse_import_file(conn, content, file.filename or "upload.xlsx")


@router.post("/commit")
def commit_import(
    body: ImportCommitIn,
    conn: sqlite3.Connection = Depends(db_dep),
    _user: dict = Depends(require_permission("import:write")),
):
    return commit_import_rows(conn, body.rows)


@router.post("/document")
async def import_document(
    file: UploadFile = File(...),
    default_plant: str = "Plant 02",
    conn: sqlite3.Connection = Depends(db_dep),
):
    """Proposal Section 45 OCR / Document extraction endpoint -> Human Validation queue."""
    content = await file.read()
    return ingest_document_bytes(conn, content, file.filename or "document.txt", default_plant=default_plant)
