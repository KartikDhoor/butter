"""Tests for Block 13C: text, code, CSV, HTML, PDF, DOCX, XLSX, OCR, and chunker."""

from __future__ import annotations

import builtins
import time
import types
from pathlib import Path

import pytest

from butter.attachments import (
    AttachmentLimits,
    AttachmentStore,
    chunk_markdown,
    extract_attachment,
)
from butter.attachments.extractors import (
    CsvExtractor,
    DocxExtractor,
    PdfExtractor,
    TextCodeExtractor,
    XlsxExtractor,
)
from butter.attachments.ocr import is_ocr_available, ocr_image_bytes


def test_text_code_csv_html_and_encodings(tmp_path: Path) -> None:
    limits = AttachmentLimits()
    ext = TextCodeExtractor()

    # Empty file
    empty = tmp_path / "empty.txt"
    empty.write_bytes(b"")
    res_empty = ext.extract(empty, limits)
    assert res_empty.text_md == ""
    assert any("Empty file" in w for w in res_empty.warnings)

    # Latin-1 + CRLF
    lat = tmp_path / "latin.txt"
    lat.write_bytes(b"caf\xe9\r\nline2\r\n")
    res_lat = ext.extract(lat, limits)
    assert "café" in res_lat.text_md
    assert res_lat.line_endings == "CRLF"
    assert any("Latin-1" in w for w in res_lat.warnings)

    # UTF-16
    u16 = tmp_path / "u16.txt"
    u16.write_bytes("hello utf16".encode("utf-16"))
    res_u16 = ext.extract(u16, limits)
    assert res_u16.text_md == "hello utf16"

    # Python code gets outline header
    py_f = tmp_path / "calc.py"
    py_f.write_text("def add(a: int, b: int) -> int:\n    return a + b\n", encoding="utf-8")
    res_py = ext.extract(py_f, limits)
    assert "## Outline" in res_py.digest_header
    assert "add" in res_py.digest_header

    # HTML uses _html_to_text
    html_f = tmp_path / "page.html"
    html_f.write_text("<html><body><h1>Title</h1><p>Body</p></body></html>", encoding="utf-8")
    res_html = ext.extract(html_f, limits)
    assert "Title" in res_html.text_md
    assert "<h1>" not in res_html.text_md

    # CSV table
    csv_f = tmp_path / "data.csv"
    csv_f.write_text("name,score\nalice,10\nbob,20\n", encoding="utf-8")
    res_csv = CsvExtractor().extract(csv_f, limits)
    assert "| name | score |" in res_csv.text_md
    assert "| alice | 10 |" in res_csv.text_md


def test_missing_optional_dependencies_return_clean_message(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import importlib
    import sys

    blocked = ("pypdf", "docx", "openpyxl", "rapidocr")
    for mod in blocked:
        monkeypatch.setitem(sys.modules, mod, None)  # type: ignore[arg-type]

    real_import = builtins.__import__
    real_import_module = importlib.import_module

    def _block_optional(name, *args, **kwargs):
        if name in blocked:
            raise ImportError(f"blocked {name}")
        return real_import(name, *args, **kwargs)

    def _block_import_module(name: str, package: str | None = None):
        if name in blocked:
            raise ImportError(f"blocked {name}")
        return real_import_module(name, package)

    monkeypatch.setattr(builtins, "__import__", _block_optional)
    monkeypatch.setattr(importlib, "import_module", _block_import_module)
    monkeypatch.setattr("butter.attachments.ocr._OCR_INSTANCE", None)
    limits = AttachmentLimits()
    dummy = tmp_path / "doc.bin"
    dummy.write_bytes(b"%PDF-1.4")

    r_pdf = PdfExtractor().extract(dummy, limits)
    assert "butter-agent[docs]" in " ".join(r_pdf.warnings)
    r_docx = DocxExtractor().extract(dummy, limits)
    assert "butter-agent[docs]" in " ".join(r_docx.warnings)
    r_xlsx = XlsxExtractor().extract(dummy, limits)
    assert "butter-agent[docs]" in " ".join(r_xlsx.warnings)
    r_ocr = ocr_image_bytes(b"\x89PNG\r\n\x1a\n")
    assert r_ocr.available is False
    assert "butter-agent[ocr]" in " ".join(r_ocr.warnings)


def test_mocked_pdf_dedupe_encrypted_and_30_page_perf(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    class _FakePage:
        def __init__(self, txt: str) -> None:
            self._txt = txt

        def extract_text(self) -> str:
            return self._txt

    class _FakeReader:
        is_encrypted = False

        def __init__(self, path: str) -> None:
            if "encrypted" in path:
                self.is_encrypted = True
                self.pages = []
            elif "malformed" in path:
                raise ValueError("bad xref")
            else:
                self.pages = [
                    _FakePage(f"ACME CORP HEADER\nBody content for page {i}\nPage Footer")
                    for i in range(1, 31)
                ]

    fake_pypdf = types.SimpleNamespace(PdfReader=_FakeReader)
    import importlib

    real_import_module = importlib.import_module

    def _fake_import_module(name: str, package: str | None = None):
        if name == "pypdf":
            return fake_pypdf
        return real_import_module(name, package)

    monkeypatch.setattr(importlib, "import_module", _fake_import_module)
    limits = AttachmentLimits(max_pdf_pages=30)

    # 30-page text PDF performance & header/footer dedupe
    p30 = tmp_path / "thirty.pdf"
    p30.write_bytes(b"%PDF-1.4")
    t0 = time.perf_counter()
    res = PdfExtractor().extract(p30, limits)
    elapsed = time.perf_counter() - t0
    assert elapsed < 2.0
    assert len(res.pages) == 30
    assert "[page 1]" in res.text_md
    assert "ACME CORP HEADER" not in res.text_md
    assert "Page Footer" not in res.text_md

    # Encrypted PDF
    p_enc = tmp_path / "encrypted.pdf"
    p_enc.write_bytes(b"%PDF-1.4")
    res_enc = PdfExtractor().extract(p_enc, limits)
    assert any("password-protected" in w for w in res_enc.warnings)

    # Malformed PDF
    p_bad = tmp_path / "malformed.pdf"
    p_bad.write_bytes(b"%PDF-1.4")
    res_bad = PdfExtractor().extract(p_bad, limits)
    assert any("Failed to read PDF" in w for w in res_bad.warnings)


def test_mocked_docx_and_xlsx(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import importlib

    real_import_module = importlib.import_module

    class _FakeDoc:
        def __init__(self, path: str) -> None:
            self.paragraphs = [
                types.SimpleNamespace(text="Heading One"),
                types.SimpleNamespace(text="Paragraph text"),
            ]
            self.tables = []

    class _FakeSheet:
        def __init__(self, rows) -> None:
            self._rows = rows

        def iter_rows(self, max_row=200, max_col=30, values_only=True):
            return self._rows

    class _FakeWB:
        def __init__(self, data_only: bool) -> None:
            self.sheetnames = ["Summary"]
            self._data_only = data_only

        def __getitem__(self, name: str):
            if self._data_only:
                return _FakeSheet([("Item", "Total"), ("A", 42)])
            return _FakeSheet([("Item", "Total"), ("A", "=SUM(B1:B2)")])

        def close(self) -> None:
            pass

    fake_docx = types.SimpleNamespace(Document=_FakeDoc)
    fake_openpyxl = types.SimpleNamespace(
        load_workbook=lambda p, read_only=True, data_only=False: _FakeWB(data_only)
    )

    def _fake_import(name: str, package: str | None = None):
        if name == "docx":
            return fake_docx
        if name == "openpyxl":
            return fake_openpyxl
        return real_import_module(name, package)

    monkeypatch.setattr(importlib, "import_module", _fake_import)
    limits = AttachmentLimits()

    d_res = DocxExtractor().extract(tmp_path / "a.docx", limits)
    assert "Heading One" in d_res.text_md

    x_res = XlsxExtractor().extract(tmp_path / "a.xlsx", limits)
    assert "## Sheet: Summary" in x_res.text_md
    assert "42 (=SUM(B1:B2))" in x_res.text_md


def test_chunk_markdown_and_extract_attachment_round_trip(tmp_path: Path) -> None:
    text = "\n".join(
        [f"# Section {i}\n" + ("word " * 80) for i in range(1, 6)]
    )
    chunks = chunk_markdown(text, attachment_id="att123", target_tokens=300, max_tokens=500)
    assert len(chunks) >= 2
    assert all(c["tokens"] <= 550 for c in chunks)
    assert chunks[0]["id"] == "att123:c0"

    py_f = tmp_path / "sample.py"
    py_f.write_text("def greet(name: str) -> str:\n    return f'hi {name}'\n", encoding="utf-8")
    store = AttachmentStore(tmp_path)
    att = store.add_file(py_f, source="path")
    ready = extract_attachment(store, att.id)
    assert ready.status == "ready"
    assert ready.extractor == "text_code"
    assert "## Outline" in store.read_digest(att.id)
    assert "def greet" in store.read_text(att.id)


@pytest.mark.skipif(not is_ocr_available(), reason="butter[ocr] not installed")
def test_real_ocr_smoke() -> None:
    assert is_ocr_available() is True
