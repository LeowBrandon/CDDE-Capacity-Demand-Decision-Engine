"""Pytest fixtures, isolated SQLite DB per test, XLSX builder, and zero-dep ASGI test client."""

from __future__ import annotations

import asyncio
import io
import json
import sys
import uuid
import xml.sax.saxutils as sax
import zipfile
from pathlib import Path
from urllib.parse import unquote, urlsplit

import pytest

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from cdde import config  # noqa: E402
from cdde.db import invalidate_rules_cache  # noqa: E402
from cdde.seed import bootstrap_database  # noqa: E402


class _SimpleResponse:
    def __init__(self, status_code: int, headers: dict[str, str], body: bytes):
        self.status_code = status_code
        self.headers = headers
        self.content = body
        self.text = body.decode("utf-8", errors="replace")

    def json(self):
        return json.loads(self.text)


class _PureAsgiClient:
    """Minimal synchronous ASGI client requiring zero third-party packages (no httpx needed)."""

    def __init__(self, app):
        self.app = app

    def request(self, method: str, url: str, *, json_body=None, files=None, headers=None) -> _SimpleResponse:
        parts = urlsplit(url)
        raw_headers: list[tuple[bytes, bytes]] = []
        hdrs = {k.lower(): v for k, v in (headers or {}).items()}
        body = b""

        if files:
            boundary = f"----cdde{uuid.uuid4().hex}"
            chunks: list[bytes] = []
            for field_name, file_tuple in files.items():
                fname, fobj, ctype = file_tuple
                fbytes = fobj.read() if hasattr(fobj, "read") else fobj
                chunks.append(
                    f"--{boundary}\r\n"
                    f'Content-Disposition: form-data; name="{field_name}"; filename="{fname}"\r\n'
                    f"Content-Type: {ctype}\r\n\r\n".encode("utf-8")
                    + fbytes
                    + b"\r\n"
                )
            chunks.append(f"--{boundary}--\r\n".encode("utf-8"))
            body = b"".join(chunks)
            hdrs.setdefault("content-type", f"multipart/form-data; boundary={boundary}")
        elif json_body is not None:
            body = json.dumps(json_body).encode("utf-8")
            hdrs.setdefault("content-type", "application/json")

        hdrs["content-length"] = str(len(body))
        for k, v in hdrs.items():
            raw_headers.append((k.encode("latin-1"), v.encode("latin-1")))

        scope = {
            "type": "http",
            "asgi": {"version": "3.0"},
            "http_version": "1.1",
            "method": method.upper(),
            "scheme": "http",
            "path": unquote(parts.path),
            "raw_path": parts.path.encode("utf-8"),
            "query_string": parts.query.encode("utf-8"),
            "headers": raw_headers,
            "server": ("testserver", 80),
            "client": ("127.0.0.1", 12345),
        }

        async def _call():
            sent = False
            status_code = 500
            resp_headers: dict[str, str] = {}
            resp_body: list[bytes] = []

            async def receive():
                nonlocal sent
                if not sent:
                    sent = True
                    return {"type": "http.request", "body": body, "more_body": False}
                return {"type": "http.disconnect"}

            async def send(message):
                nonlocal status_code
                if message["type"] == "http.response.start":
                    status_code = message["status"]
                    for hk, hv in message.get("headers", []):
                        resp_headers[hk.decode("latin-1").lower()] = hv.decode("latin-1")
                elif message["type"] == "http.response.body":
                    resp_body.append(message.get("body", b""))

            await self.app(scope, receive, send)
            return _SimpleResponse(status_code, resp_headers, b"".join(resp_body))

        return asyncio.run(_call())

    def get(self, url: str, headers=None):
        return self.request("GET", url, headers=headers)

    def post(self, url: str, json=None, files=None, headers=None):
        return self.request("POST", url, json_body=json, files=files, headers=headers)

    def put(self, url: str, json=None, headers=None):
        return self.request("PUT", url, json_body=json, headers=headers)

    def delete(self, url: str, headers=None):
        return self.request("DELETE", url, headers=headers)


def build_xlsx_bytes(headers: list[str], rows: list[list]) -> bytes:
    """Create a valid minimal OOXML .xlsx workbook using stdlib zipfile."""
    all_rows = [headers] + rows
    shared: list[str] = []
    shared_idx: dict[str, int] = {}

    def si(text: str) -> int:
        if text not in shared_idx:
            shared_idx[text] = len(shared)
            shared.append(text)
        return shared_idx[text]

    def col_name(i: int) -> str:
        res = ""
        n = i + 1
        while n:
            n, r = divmod(n - 1, 26)
            res = chr(65 + r) + res
        return res

    sheet_rows_xml = []
    for r_i, row in enumerate(all_rows, start=1):
        cells_xml = []
        for c_i, val in enumerate(row):
            ref = f"{col_name(c_i)}{r_i}"
            if val is None or val == "":
                continue
            if isinstance(val, (int, float)):
                cells_xml.append(f'<c r="{ref}"><v>{val}</v></c>')
            else:
                idx = si(str(val))
                cells_xml.append(f'<c r="{ref}" t="s"><v>{idx}</v></c>')
        sheet_rows_xml.append(f'<row r="{r_i}">{"".join(cells_xml)}</row>')

    sheet_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
        f'<sheetData>{"".join(sheet_rows_xml)}</sheetData></worksheet>'
    )
    ss_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        f'<sst xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" count="{len(shared)}" uniqueCount="{len(shared)}">'
        + "".join(f"<si><t>{sax.escape(s)}</t></si>" for s in shared)
        + "</sst>"
    )
    content_types = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
        '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
        '<Default Extension="xml" ContentType="application/xml"/>'
        '<Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>'
        '<Override PartName="/xl/worksheets/sheet1.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>'
        '<Override PartName="/xl/sharedStrings.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sharedStrings+xml"/>'
        "</Types>"
    )
    rels = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="xl/workbook.xml"/>'
        "</Relationships>"
    )
    wb_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
        'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
        '<sheets><sheet name="Demands" sheetId="1" r:id="rId1"/></sheets></workbook>'
    )
    wb_rels = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet1.xml"/>'
        '<Relationship Id="rId2" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/sharedStrings" Target="sharedStrings.xml"/>'
        "</Relationships>"
    )

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("[Content_Types].xml", content_types)
        zf.writestr("_rels/.rels", rels)
        zf.writestr("xl/workbook.xml", wb_xml)
        zf.writestr("xl/_rels/workbook.xml.rels", wb_rels)
        zf.writestr("xl/sharedStrings.xml", ss_xml)
        zf.writestr("xl/worksheets/sheet1.xml", sheet_xml)
    return buf.getvalue()


@pytest.fixture()
def client(tmp_path):
    """Provide an isolated FastAPI test client backed by a fresh temporary SQLite DB."""
    db_file = str(tmp_path / "test_cdde_v2.db")
    config.DB_PATH = db_file
    invalidate_rules_cache(db_file)
    bootstrap_database(db_file)

    from app import create_app

    fastapi_app = create_app()
    yield _PureAsgiClient(fastapi_app)
    invalidate_rules_cache(db_file)
