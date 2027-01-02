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


def test_serve_ensure_extras_endpoint_state(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ag = build_agent(model="qwen2.5-coder:3b", provider=_DummyProv(), workspace_path=tmp_path)
    state = ServeState(ag)
    monkeypatch.setattr(
        extras_mod,
        "ensure_all_missing_extras",
        lambda **kw: {
            "ocr": (True, "ocr already installed"),
            "docs": (True, "ok"),
            "search": (True, "ok"),
        },
    )
    missing = state.ensure_extras_async()
    assert set(missing.keys()) == {"docs", "ocr", "search"}
