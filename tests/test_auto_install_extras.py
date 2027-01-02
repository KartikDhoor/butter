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
