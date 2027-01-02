"""Tests for automatic optional extra detection and installation."""

from __future__ import annotations

import subprocess
import types
from pathlib import Path

import pytest

from butter.attachments import extras as extras_mod
from butter.cli import build_agent
from butter.core import Message
from butter.providers.base import ChatResponse, Provider
from butter.serve import ServeState


class _DummyProv(Provider):
    name = "ollama"
    model = "qwen2.5-coder:3b"

    def chat(self, *args, **kwargs):
        return ChatResponse(message=Message(role="assistant", content="ok"))


def test_check_missing_extras_and_auto_install(monkeypatch: pytest.MonkeyPatch) -> None:
    extras_mod._ATTEMPTED_GROUPS.clear()
    calls: list[list[str]] = []

    monkeypatch.setattr(
        extras_mod,
        "check_missing_extras",
        lambda: {"ocr": ["rapidocr", "onnxruntime", "pillow"], "docs": [], "search": []},
    )
    monkeypatch.setattr(
        subprocess,
        "run",
        lambda cmd, *a, **kw: (
            calls.append(list(cmd)) or types.SimpleNamespace(returncode=0, stdout="", stderr="")
        ),
    )

    ok, msg = extras_mod.ensure_extra_installed("ocr", force_in_test=True)
    assert ok is True
    assert "Installed ocr" in msg
    assert len(calls) == 1
    assert "rapidocr" in calls[0]

    # Offline mode skips install
    extras_mod._ATTEMPTED_GROUPS.clear()
    ok_off, msg_off = extras_mod.ensure_extra_installed("ocr", offline=True, force_in_test=True)
    assert ok_off is False
    assert "skipped" in msg_off


def test_serve_needs_install_event_and_install_continues_extraction(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import base64
    import time

    ag = build_agent(model="qwen2.5-coder:3b", provider=_DummyProv(), workspace_path=tmp_path)
    state = ServeState(ag)
    events: list[tuple[str, dict]] = []
    orig_emit = state.emit_custom_event
    def _rec_emit(name: str, data: dict) -> None:
        events.append((name, data))
        orig_emit(name, data)

    state.emit_custom_event = _rec_emit  # type: ignore[method-assign]

    monkeypatch.setattr(
        extras_mod,
        "check_missing_extras",
        lambda: {"ocr": ["rapidocr", "onnxruntime", "pillow"], "docs": [], "search": []},
    )
    monkeypatch.setattr(extras_mod, "is_always_install_enabled", lambda: False)

    png_bytes = (
        b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01"
        b"\x08\x02\x00\x00\x00\x90wS\xde"
    )
    res = state.upload_attachment(
        name="figure-65.png",
        content_base64=base64.b64encode(png_bytes).decode("ascii"),
        source="drop",
    )
    assert res["status"] == "needs_install"
    assert any(n == "attachment_needs_install" and "60 MB" in d["message"] for n, d in events)

    # Progress & word_count / no_text_image emitted when extraction runs
    from butter.attachments.store import AttachmentStore

    store = AttachmentStore(tmp_path)
    meta = store.load_meta(res["id"])
    assert meta is not None
    state._start_attachment_extraction(store, meta)
    for _ in range(40):
        if any(n in ("attachment_ready", "attachment_failed") for n, _ in events):
            break
        time.sleep(0.05)
    assert any(n == "attachment_progress" for n, _ in events)


def test_docs_extractors_require_consent_and_no_startup_auto_install(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import base64
    import builtins
    import sys

    from butter.attachments.extractors import (
        AttachmentLimits,
        DocxExtractor,
        PdfExtractor,
        XlsxExtractor,
    )

    called: list[str] = []
    monkeypatch.setattr(extras_mod, "is_always_install_enabled", lambda: False)
    monkeypatch.setattr(
        extras_mod,
        "ensure_extra_installed",
        lambda grp, **kw: called.append(grp) or (False, "blocked"),
    )

    # Ensure ensure_all_missing_extras does not install without consent
    res_all = extras_mod.ensure_all_missing_extras(force_in_test=True)
    assert all(ok is False for ok, _ in res_all.values())
    assert called == []

    # Block pypdf, docx, openpyxl imports to verify extractors do not auto-install
    for mod in ("pypdf", "docx", "openpyxl"):
        sys.modules.pop(mod, None)
    orig_import = builtins.__import__

    def _block_docs(name: str, *a, **kw):
        if name in ("pypdf", "docx", "openpyxl"):
            raise ImportError(name)
        return orig_import(name, *a, **kw)

    monkeypatch.setattr(builtins, "__import__", _block_docs)
    limits = AttachmentLimits()
    dummy = tmp_path / "doc.pdf"
    dummy.write_bytes(b"%PDF-1.4")
    r_pdf = PdfExtractor().extract(dummy, limits)
    r_docx = DocxExtractor().extract(dummy, limits)
    r_xlsx = XlsxExtractor().extract(dummy, limits)
    assert "butter-agent[docs]" in r_pdf.warnings[0]
    assert "butter-agent[docs]" in r_docx.warnings[0]
    assert "butter-agent[docs]" in r_xlsx.warnings[0]
    assert called == []

    # Serve upload_attachment on .pdf emits docs needs_install (~10 MB)
    monkeypatch.setattr(
        extras_mod,
        "check_missing_extras",
        lambda: {
            "ocr": [],
            "docs": ["pypdf", "python-docx", "openpyxl", "pypdfium2"],
            "search": [],
        },
    )
    ag = build_agent(model="qwen2.5-coder:3b", provider=_DummyProv(), workspace_path=tmp_path)
    state = ServeState(ag)
    events: list[tuple[str, dict]] = []
    state.emit_custom_event = lambda n, d: events.append((n, d))  # type: ignore[method-assign]
    up = state.upload_attachment(
        name="report.pdf",
        content_base64=base64.b64encode(b"%PDF-1.4").decode("ascii"),
        source="picker",
    )
    assert up["status"] == "needs_install"
    assert up["needed_group"] == "docs"
    assert any(
        n == "attachment_needs_install"
        and d["group"] == "docs"
        and "10 MB" in d["message"]
        for n, d in events
    )


def test_prepare_prompt_with_image_ocr_and_no_text_note(tmp_path: Path) -> None:
    from butter.attachments.store import AttachmentStore

    ag = build_agent(model="qwen2.5-coder:3b", provider=_DummyProv(), workspace_path=tmp_path)
    state = ServeState(ag)
    store = AttachmentStore(tmp_path)
    png_bytes = (
        b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01"
        b"\x08\x02\x00\x00\x00\x90wS\xde"
    )

    # 1) Image with OCR text -> included in prompt with Pinned attachments
    att_ok = store.add_bytes(name="screen.png", raw_bytes=png_bytes, source="paste")
    store.save_extracted(
        att_ok.id,
        text_md="Error: connection refused on port 8080",
        tokens_estimate=12,
        extractor="ocr",
    )

    prompt_ok, warnings_ok = state.prepare_prompt_with_attachments(
        "Explain this error", [{"id": att_ok.id}]
    )
    assert warnings_ok == []
    assert "Pinned attachments:" in prompt_ok
    assert "Error: connection refused on port 8080" in prompt_ok

    # 2) Image with no OCR text -> explicit note in prompt
    att_empty = store.add_bytes(name="photo.png", raw_bytes=png_bytes + b"\x00", source="picker")
    store.save_extracted(
        att_empty.id,
        text_md="",
        tokens_estimate=0,
        extractor="ocr",
    )

    prompt_empty, warnings_empty = state.prepare_prompt_with_attachments(
        "What is in this photo?", [{"id": att_empty.id}]
    )
    assert warnings_empty == []
    assert "Pinned attachments:" in prompt_empty
    assert "Image attached but no text could be read" in prompt_empty

    # 3) Waiting on active extraction event before preparing prompt + Sent notices
    import threading

    from butter.ui.events import ContextNotice

    notices: list[str] = []
    ag.event_bus.subscribe(
        lambda ev: notices.append(ev.message) if isinstance(ev, ContextNotice) else None
    )
    att_wait = store.add_bytes(name="delayed.png", raw_bytes=png_bytes + b"\x01", source="paste")
    ev = threading.Event()
    state._att_events = {att_wait.id: ev}

    def _finish_soon() -> None:
        store.save_extracted(
            att_wait.id,
            text_md="Delayed OCR text ready",
            tokens_estimate=8,
            extractor="ocr",
        )
        ev.set()

    threading.Timer(0.05, _finish_soon).start()
    prompt_wait, _ = state.prepare_prompt_with_attachments(
        "Read delayed image", [{"id": att_wait.id}]
    )
    assert "Delayed OCR text ready" in prompt_wait
    assert any("Sent delayed.png to AI (OCR read 4 words" in n for n in notices)
