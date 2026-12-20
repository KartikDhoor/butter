"""Tests for Session 5.2 RichRenderer (thinking panels, tool panels, risk colors)."""

from __future__ import annotations

from rich.console import Console

from butter.cli import _should_use_tui
from butter.core import Risk, ToolCall, ToolResult
from butter.ui import (
    RISK_STYLES,
    ContextNotice,
    EventBus,
    RichRenderer,
    TaskFinished,
    ThinkingDelta,
    ToolFinished,
    ToolRequested,
)


def test_rich_renderer_panels_risk_colors_and_masking() -> None:
    """RichRenderer renders thinking/answer panels, risk labels/colors, and masks secrets."""
    console = Console(record=True, width=80, force_terminal=True)
    secret = "sk-rich-secret-1234567890"
    renderer = RichRenderer(console=console, verbose=True, extra_secrets=(secret,))
    bus = EventBus()
    bus.subscribe(renderer.on_event)

    call_read = ToolCall(id="c1", name="read_file", arguments={"path": "a.py"})
    bus.emit(ThinkingDelta(text="Let me check a.py"))
    bus.emit(ToolRequested(call=call_read, risk=Risk.READ))
    bus.emit(ToolFinished(call=call_read, result=ToolResult(ok=True, output="line1\n")))

    call_exec = ToolCall(id="c2", name="run_command", arguments={"command": "echo hi"})
    bus.emit(ToolRequested(call=call_exec, risk=Risk.EXEC))
    bus.emit(ToolFinished(call=call_exec, result=ToolResult(ok=False, output=f"bad {secret}")))

    bus.emit(ContextNotice(message="Compacted 4 turns"))
    bus.emit(ThinkingDelta(text=f"Done with {secret}"))
    bus.emit(TaskFinished(reason="done", turns=2, tool_calls_count=2, text="Done"))

    text = console.export_text()
    assert "Thinking" in text
    assert "READ · read_file (ok)" in text
    assert "EXEC · run_command (failed)" in text
    assert "[context] Compacted 4 turns" in text
    assert "Butter" in text
    assert secret not in text
    assert "***REDACTED***" in text


def test_risk_styles_cover_all_risks() -> None:
    """Every Risk enum member has an assigned color and label in RISK_STYLES."""
    for risk in Risk:
        assert risk in RISK_STYLES
        color, label = RISK_STYLES[risk]
        assert color
        assert label


def test_rich_renderer_end_turn_and_cancel() -> None:
    """end_turn flushes fallback text and on_cancel renders cancellation notice."""
    console = Console(record=True, width=80, force_terminal=True)
    renderer = RichRenderer(console=console)
    renderer.end_turn("Final fallback.")
    renderer.on_cancel()
    out = console.export_text()
    assert "Final fallback." in out
    assert "[Generation cancelled by user]" in out


def test_should_use_tui_respects_plain_and_no_color(monkeypatch: object) -> None:
    """_should_use_tui returns False under --plain or NO_COLOR."""
    assert not _should_use_tui(plain=True)
    monkeypatch.setenv("NO_COLOR", "1")  # type: ignore[attr-defined]
    assert not _should_use_tui(plain=False)
