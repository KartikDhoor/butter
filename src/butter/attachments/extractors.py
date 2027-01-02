"""Document, code, Office, PDF, and image extractors (Block 13C, Steps 17-23)."""

from __future__ import annotations

import csv
import importlib
import io
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal, Protocol

from butter.attachments.chunker import chunk_markdown
from butter.attachments.models import Attachment, AttachmentKind, estimate_attachment_tokens
from butter.attachments.ocr import ocr_image_bytes
from butter.attachments.policy import AttachmentLimits
from butter.attachments.store import AttachmentStore
from butter.attachments.vision import describe_image_with_vision, load_vision_config
from butter.tools.fetch_url import _html_to_text
from butter.tools.outline import SUPPORTED_SUFFIXES as OUTLINE_SUFFIXES
from butter.tools.outline import render_outline_for_file

ProgressCallback = Callable[[int, int, str], None]


@dataclass(frozen=True)
class ExtractResult:
    """Normalized extraction result."""

    text_md: str
    pages: tuple[str, ...] = ()
    warnings: tuple[str, ...] = ()
    confidence: float = 1.0
    extractor: str = "text"
    digest_header: str = ""
    line_endings: str = "LF"


class Extractor(Protocol):
    """Protocol implemented by all attachment extractors."""

    name: str

    def extract(
        self,
        path: Path,
        limits: AttachmentLimits,
        *,
        on_progress: ProgressCallback | None = None,
    ) -> ExtractResult: ...


def _decode_text_bytes(raw: bytes) -> tuple[str, str, tuple[str, ...]]:
    """Decode text with UTF-8 / UTF-8-BOM / UTF-16 / Latin-1 fallback and CRLF detection."""
    warnings: list[str] = []
    if not raw:
        return "", "LF", ("Empty file (0 bytes).",)

    if raw.startswith(b"\xef\xbb\xbf"):
        text = raw.decode("utf-8-sig", errors="replace")
    elif raw.startswith((b"\xff\xfe", b"\xfe\xff")):
        text = raw.decode("utf-16", errors="replace")
        warnings.append("Decoded UTF-16 text.")
    else:
        try:
            text = raw.decode("utf-8")
        except UnicodeDecodeError:
            text = raw.decode("latin-1")
            warnings.append("Decoded using Latin-1 fallback (non-UTF-8 bytes).")

    crlf_count = text.count("\r\n")
    lf_only = text.count("\n") - crlf_count
    if crlf_count > 0 and lf_only > 0:
        line_endings = "mixed"
    elif crlf_count > 0:
        line_endings = "CRLF"
    else:
        line_endings = "LF"

    normalized = text.replace("\r\n", "\n").replace("\r", "\n")
    return normalized, line_endings, tuple(warnings)


class TextCodeExtractor:
    """Extract text, markdown, HTML, and source code (with outline digest header)."""

    name = "text_code"

    def extract(
        self,
        path: Path,
        limits: AttachmentLimits,
        *,
        on_progress: ProgressCallback | None = None,
    ) -> ExtractResult:
        if on_progress is not None:
            on_progress(1, 1, "Extracting text...")
        raw = path.read_bytes()
        text, line_endings, warnings = _decode_text_bytes(raw)
        if not text:
            return ExtractResult(
                text_md="",
                pages=(),
                warnings=warnings,
                extractor=self.name,
                line_endings=line_endings,
            )

        ext = path.suffix.lower()
        if ext in (".html", ".htm"):
            cleaned = _html_to_text(text)
            return ExtractResult(
                text_md=cleaned,
                pages=(cleaned,),
                warnings=warnings,
                extractor="html",
                line_endings=line_endings,
            )

        digest_header = ""
        if ext in OUTLINE_SUFFIXES:
            outline = render_outline_for_file(path, path.name)
            if outline and not outline.startswith("Error:"):
                digest_header = f"## Outline\n{outline}"

        return ExtractResult(
            text_md=text,
            pages=(text,),
            warnings=warnings,
            extractor=self.name,
            digest_header=digest_header,
            line_endings=line_endings,
        )


class CsvExtractor:
    """Extract CSV/TSV into a readable markdown table."""

    name = "csv"

    def extract(
        self,
        path: Path,
        limits: AttachmentLimits,
        *,
        on_progress: ProgressCallback | None = None,
    ) -> ExtractResult:
        if on_progress is not None:
            on_progress(1, 1, "Extracting text...")
        raw = path.read_bytes()
        text, line_endings, warnings = _decode_text_bytes(raw)
        if not text.strip():
            return ExtractResult(
                text_md="",
                warnings=warnings or ("Empty CSV file.",),
                extractor=self.name,
                line_endings=line_endings,
            )
        delimiter = "\t" if path.suffix.lower() == ".tsv" else ","
        rows = list(csv.reader(io.StringIO(text), delimiter=delimiter))
        if not rows:
            return ExtractResult(text_md="", warnings=("No CSV rows.",), extractor=self.name)

        max_rows = 200
        max_cols = 30
        warns = list(warnings)
        if len(rows) > max_rows:
            warns.append(f"CSV truncated to {max_rows} of {len(rows)} rows.")
            rows = rows[:max_rows]
        header = [c.replace("|", "\\|").strip() for c in rows[0][:max_cols]]
        md_lines = [
            "| " + " | ".join(header) + " |",
            "| " + " | ".join("---" for _ in header) + " |",
        ]
        for row in rows[1:]:
            cells = [c.replace("|", "\\|").strip() for c in row[:max_cols]]
            while len(cells) < len(header):
                cells.append("")
            md_lines.append("| " + " | ".join(cells) + " |")
        md = "\n".join(md_lines)
        return ExtractResult(
            text_md=md,
            pages=(md,),
            warnings=tuple(warns),
            extractor=self.name,
            line_endings=line_endings,
        )


def _dedupe_pdf_headers_footers(pages: list[str]) -> list[str]:
    """Strip lines that repeat at the top or bottom of >= 60% of pages."""
    if len(pages) < 3:
        return pages
    first_lines: Counter[str] = Counter()
    last_lines: Counter[str] = Counter()
    split_pages: list[list[str]] = []
    for p in pages:
        lns = [ln.strip() for ln in p.splitlines() if ln.strip()]
        split_pages.append(lns)
        if lns:
            first_lines[lns[0]] += 1
            last_lines[lns[-1]] += 1
    thresh = max(2, int(len(pages) * 0.6))
    repeated_headers = {k for k, v in first_lines.items() if v >= thresh and len(k) < 120}
    repeated_footers = {k for k, v in last_lines.items() if v >= thresh and len(k) < 120}

    cleaned: list[str] = []
    for lns in split_pages:
        if lns and lns[0] in repeated_headers:
            lns = lns[1:]
        if lns and lns[-1] in repeated_footers:
            lns = lns[:-1]
        cleaned.append("\n".join(lns))
    return cleaned


class PdfExtractor:
    """Extract PDF text layer via pypdf, with optional pypdfium2 + OCR for scanned pages."""

    name = "pdf"

    def extract(
        self,
        path: Path,
        limits: AttachmentLimits,
        *,
        on_progress: ProgressCallback | None = None,
    ) -> ExtractResult:
        pypdf: Any = None
        try:
            pypdf = importlib.import_module("pypdf")
        except ImportError:
            from butter.attachments.extras import (
                ensure_extra_installed,
                is_always_install_enabled,
            )

            if is_always_install_enabled():
                ok, _ = ensure_extra_installed("docs")
                if ok:
                    try:
                        pypdf = importlib.import_module("pypdf")
                    except ImportError:
                        pypdf = None
            if pypdf is None:
                return ExtractResult(
                    text_md="",
                    warnings=(
                        "PDF extraction requires optional extra: pip install butter-agent[docs]",
                    ),
                    confidence=0.0,
                    extractor=self.name,
                )

        if on_progress is not None:
            on_progress(1, 1, "Extracting text...")
        warnings: list[str] = []
        raw_pages: list[str] = []
        try:
            reader = pypdf.PdfReader(str(path))
            if getattr(reader, "is_encrypted", False):
                return ExtractResult(
                    text_md="",
                    warnings=("PDF is password-protected and cannot be extracted.",),
                    confidence=0.0,
                    extractor=self.name,
                )
            total = min(len(reader.pages), limits.max_pdf_pages)
            if len(reader.pages) > limits.max_pdf_pages:
                warnings.append(
                    f"PDF truncated at {limits.max_pdf_pages} of {len(reader.pages)} pages."
                )
            for idx in range(total):
                if on_progress is not None:
                    on_progress(idx + 1, total, f"Reading page {idx + 1}/{total}...")
                txt = reader.pages[idx].extract_text() or ""
                raw_pages.append(txt.strip())
        except Exception as exc:
            return ExtractResult(
                text_md="",
                warnings=(f"Failed to read PDF: {exc}",),
                confidence=0.0,
                extractor=self.name,
            )

        # Render and OCR scanned pages when pypdfium2 is installed
        scanned_indices = [i for i, p in enumerate(raw_pages) if len(p.strip()) < 20]
        if scanned_indices:
            try:
                pdfium = importlib.import_module("pypdfium2")
                pdf_doc = pdfium.PdfDocument(str(path))
                try:
                    for pos, page_idx in enumerate(scanned_indices, start=1):
                        if on_progress is not None:
                            on_progress(
                                pos,
                                len(scanned_indices),
                                f"Reading page {page_idx + 1}/{total} (OCR)...",
                            )
                        page = pdf_doc[page_idx]
                        try:
                            bitmap = page.render(scale=180 / 72)
                            pil_img = bitmap.to_pil()
                            buf = io.BytesIO()
                            pil_img.save(buf, format="PNG")
                            ocr_res = ocr_image_bytes(buf.getvalue())
                            if ocr_res.text:
                                raw_pages[page_idx] = ocr_res.text
                            for w in ocr_res.warnings:
                                if w not in warnings:
                                    warnings.append(w)
                        finally:
                            if hasattr(page, "close"):
                                page.close()
                finally:
                    if hasattr(pdf_doc, "close"):
                        pdf_doc.close()
            except ImportError:
                warnings.append(
                    f"{len(scanned_indices)} scanned PDF page(s) skipped "
                    "(install butter-agent[docs,ocr] for scanned PDFs)."
                )

        deduped = _dedupe_pdf_headers_footers(raw_pages)
        rendered_pages = [f"[page {i}]\n{txt}".strip() for i, txt in enumerate(deduped, start=1)]
        return ExtractResult(
            text_md="\n\n".join(rendered_pages),
            pages=tuple(deduped),
            warnings=tuple(warnings),
            confidence=1.0 if not scanned_indices else 0.85,
            extractor=self.name,
        )


class DocxExtractor:
    """Extract DOCX paragraphs and tables via python-docx."""

    name = "docx"

    def extract(
        self,
        path: Path,
        limits: AttachmentLimits,
        *,
        on_progress: ProgressCallback | None = None,
    ) -> ExtractResult:
        docx_mod: Any = None
        try:
            docx_mod = importlib.import_module("docx")
        except ImportError:
            from butter.attachments.extras import (
                ensure_extra_installed,
                is_always_install_enabled,
            )

            if is_always_install_enabled():
                ok, _ = ensure_extra_installed("docs")
                if ok:
                    try:
                        docx_mod = importlib.import_module("docx")
                    except ImportError:
                        docx_mod = None
            if docx_mod is None:
                return ExtractResult(
                    text_md="",
                    warnings=(
                        "DOCX extraction requires optional extra: pip install butter-agent[docs]",
                    ),
                    confidence=0.0,
                    extractor=self.name,
                )
        if on_progress is not None:
            on_progress(1, 1, "Extracting text...")
        try:
            doc = docx_mod.Document(str(path))
            parts: list[str] = []
            for para in doc.paragraphs:
                t = para.text.strip()
                if t:
                    parts.append(t)
            for tbl in doc.tables:
                for r_idx, row in enumerate(tbl.rows[:200]):
                    cells = [c.text.replace("|", "\\|").strip() for c in row.cells[:30]]
                    parts.append("| " + " | ".join(cells) + " |")
                    if r_idx == 0:
                        parts.append("| " + " | ".join("---" for _ in cells) + " |")
            md = "\n\n".join(parts)
            return ExtractResult(text_md=md, pages=(md,), extractor=self.name)
        except Exception as exc:
            return ExtractResult(
                text_md="",
                warnings=(f"Failed to read DOCX: {exc}",),
                confidence=0.0,
                extractor=self.name,
            )


class XlsxExtractor:
    """Extract XLSX sheets read-only with formulas and cached values."""

    name = "xlsx"

    def extract(
        self,
        path: Path,
        limits: AttachmentLimits,
        *,
        on_progress: ProgressCallback | None = None,
    ) -> ExtractResult:
        openpyxl: Any = None
        try:
            openpyxl = importlib.import_module("openpyxl")
        except ImportError:
            from butter.attachments.extras import (
                ensure_extra_installed,
                is_always_install_enabled,
            )

            if is_always_install_enabled():
                ok, _ = ensure_extra_installed("docs")
                if ok:
                    try:
                        openpyxl = importlib.import_module("openpyxl")
                    except ImportError:
                        openpyxl = None
            if openpyxl is None:
                return ExtractResult(
                    text_md="",
                    warnings=(
                        "XLSX extraction requires optional extra: pip install butter-agent[docs]",
                    ),
                    confidence=0.0,
                    extractor=self.name,
                )
        if on_progress is not None:
            on_progress(1, 1, "Extracting text...")
        warnings: list[str] = []
        sections: list[str] = []
        wb_f = None
        wb_v = None
        try:
            wb_f = openpyxl.load_workbook(str(path), read_only=True, data_only=False)
            wb_v = openpyxl.load_workbook(str(path), read_only=True, data_only=True)
            max_rows = 200
            max_cols = 30
            for sname in wb_f.sheetnames:
                ws_f = wb_f[sname]
                ws_v = wb_v[sname] if sname in wb_v.sheetnames else ws_f
                lines = [f"## Sheet: {sname}"]
                f_rows = list(ws_f.iter_rows(max_row=max_rows, max_col=max_cols, values_only=True))
                v_rows = list(ws_v.iter_rows(max_row=max_rows, max_col=max_cols, values_only=True))
                if len(f_rows) >= max_rows:
                    warnings.append(f"Sheet '{sname}' truncated at {max_rows} rows.")
                for r_idx, f_row in enumerate(f_rows):
                    v_row = v_rows[r_idx] if r_idx < len(v_rows) else f_row
                    cells: list[str] = []
                    for c_idx, f_val in enumerate(f_row):
                        v_val = v_row[c_idx] if c_idx < len(v_row) else f_val
                        if isinstance(f_val, str) and f_val.startswith("="):
                            cells.append(f"{v_val} ({f_val})")
                        else:
                            cells.append("" if v_val is None else str(v_val))
                    lines.append("| " + " | ".join(c.replace("|", "\\|") for c in cells) + " |")
                    if r_idx == 0 and cells:
                        lines.append("| " + " | ".join("---" for _ in cells) + " |")
                sections.append("\n".join(lines))
            md = "\n\n".join(sections)
            return ExtractResult(
                text_md=md,
                pages=tuple(sections),
                warnings=tuple(warnings),
                extractor=self.name,
            )
        except Exception as exc:
            return ExtractResult(
                text_md="",
                warnings=(f"Failed to read XLSX: {exc}",),
                confidence=0.0,
                extractor=self.name,
            )
        finally:
            if wb_f is not None:
                wb_f.close()
            if wb_v is not None:
                wb_v.close()


class ImageExtractor:
    """Extract text from images via OCR (default) or opt-in Ollama vision."""

    name = "image_ocr"

    def extract(
        self,
        path: Path,
        limits: AttachmentLimits,
        *,
        on_progress: ProgressCallback | None = None,
    ) -> ExtractResult:
        if on_progress is not None:
            on_progress(0, 1, "Reading image (OCR)...")
        raw = path.read_bytes()
        ocr_res = ocr_image_bytes(
            raw,
            on_progress=(
                lambda msg: on_progress(0, 1, "First OCR run loads the model, it can take ~20 s")
                if "loading" in msg.lower()
                else on_progress(0, 1, msg)
            )
            if on_progress
            else None,
        )
        if ocr_res.text:
            return ExtractResult(
                text_md=ocr_res.text,
                pages=(ocr_res.text,),
                warnings=ocr_res.warnings,
                confidence=ocr_res.mean_confidence,
                extractor=self.name,
            )
        v_cfg = load_vision_config()
        if v_cfg.enabled:
            v_text, v_warn = describe_image_with_vision(raw, config=v_cfg)
            return ExtractResult(
                text_md=v_text,
                pages=(v_text,) if v_text else (),
                warnings=ocr_res.warnings + v_warn,
                confidence=0.8 if v_text else 0.0,
                extractor="image_vision",
            )
        return ExtractResult(
            text_md="",
            pages=(),
            warnings=ocr_res.warnings,
            confidence=0.0,
            extractor=self.name,
        )


def get_extractor_for_kind(kind: AttachmentKind, path: Path) -> Extractor:
    """Select the appropriate extractor for an attachment kind/extension."""
    if kind == "pdf":
        return PdfExtractor()
    if kind == "docx":
        return DocxExtractor()
    if kind == "xlsx":
        return XlsxExtractor()
    if kind == "csv":
        return CsvExtractor()
    if kind == "image":
        return ImageExtractor()
    return TextCodeExtractor()


def extract_attachment(
    store: AttachmentStore,
    attachment_id: str,
    *,
    on_progress: ProgressCallback | None = None,
) -> Attachment:
    """Run the registered extractor on a stored attachment and persist text/chunks/digest."""
    meta = store.load_meta(attachment_id)
    if meta is None:
        raise FileNotFoundError(f"Attachment {attachment_id!r} not found.")
    orig = store.original_path(attachment_id)
    if orig is None:
        raise FileNotFoundError(f"Original file for attachment {attachment_id!r} not found.")

    extractor = get_extractor_for_kind(meta.kind, orig)
    res = extractor.extract(orig, store.limits, on_progress=on_progress)
    chunks = chunk_markdown(res.text_md, attachment_id=meta.id) if res.text_md else []
    tok_est = estimate_attachment_tokens(res.text_md, kind=meta.kind, pages=len(res.pages))
    digest_parts: list[str] = []
    if res.digest_header:
        digest_parts.append(res.digest_header)
    if res.warnings:
        digest_parts.append("Warnings: " + "; ".join(res.warnings))
    if res.text_md:
        digest_parts.append(res.text_md[:600])
    digest_md = "\n\n".join(digest_parts)
    status: Literal["ready", "failed"] = "ready" if (res.text_md or not res.warnings) else "failed"
    return store.save_extracted(
        meta.id,
        text_md=res.text_md,
        digest_md=digest_md,
        chunks=chunks,
        pages=len(res.pages),
        tokens_estimate=tok_est,
        extractor=res.extractor,
        warnings=res.warnings,
        status=status,
    )
