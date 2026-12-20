"""Tests for --plain mode and NO_COLOR zero-ANSI guarantees (Session 5.8)."""

from __future__ import annotations

import io
import os
from pathlib import Path
from typing import Any

import pytest
from rich.console import Console as RealConsole

from butter.agent import Agent, AgentConfig
from butter.cli import _should_use_tui, create_parser, main, run_interactive_chat, run_single_task
from butter.core import Message, Risk, ToolCall, ToolResult
from butter.permissions import (
    NeedsAsk,
    PermissionEngine,
    prompt_user_permission,
    render_permission_panel,
)
from butter.permissions.prompt_ui import _is_plain_mode
from butter.providers.base import ChatResponse, Provider
from butter.tools import Tool, ToolExecutor, ToolRegistry


class _PlainDummyTool(Tool):
    name = "read_file"
    description = "Dummy read"
    description_short = "Dummy read"
    parameters: dict[str, Any] = {"type": "object", "properties": {}}
    risk = Risk.READ

    def execute(self, arguments: dict[str, Any], context: Any) -> ToolResult:
        return ToolResult(ok=True, output="hello plain")


class _PlainWriteTool(Tool):
    name = "write_file"
    description = "Dummy write"
    description_short = "Dummy write"
    parameters: dict[str, Any] = {"type": "object", "properties": {}}
    risk = Risk.WRITE

    def preview(self, arguments: dict[str, Any]) -> str:
        return "--- a/f.txt\n+++ b/f.txt\n@@ -1 +1 @@\n-old\n+new"

    def execute(self, arguments: dict[str, Any], context: Any) -> ToolResult:
        return ToolResult(ok=True, output="wrote f.txt")


class _PlainFakeProvider(Provider):
    name = "fake"
    model = "fake-model"

    def __init__(self, tool_name: str = "read_file") -> None:
        self._step = 0
        self._tool_name = tool_name

    def chat(
        self,
        messages: list[Message],
        tools: list[Any],
        on_delta: Any = None,
        cancel: Any = None,
    ) -> ChatResponse:
        self._step += 1
        if self._step == 1:
            return ChatResponse(
                message=Message(
                    role="assistant",
                    content="",
                    tool_calls=[ToolCall(id="t1", name=self._tool_name, arguments={})],
                ),
                finish_reason="tool_calls",
            )
        text = "Plain answer."
        if on_delta is not None:
            on_delta(text)
        return ChatResponse(
            message=Message(role="assistant", content=text),
            finish_reason="stop",
        )


def _force_rich_terminal(monkeypatch: Any) -> None:
    """Force every rich.console.Console(...) call to behave as an ANSI TTY."""

    class _ForcedConsole(RealConsole):
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            kwargs["force_terminal"] = True
            kwargs["legacy_windows"] = False
            kwargs.setdefault("color_system", "truecolor")
            super().__init__(*args, **kwargs)

    monkeypatch.setattr("rich.console.Console", _ForcedConsole)


def test_parser_plain_flag_and_main_forwarding(monkeypatch: Any, tmp_path: Path) -> None:
    args = create_parser().parse_args(["--plain", "chat"])
    assert args.plain is True

    captured: dict[str, Any] = {}

    def _fake_chat(agent: Agent, **kwargs: Any) -> int:
        captured.update(kwargs)
        return 0

    monkeypatch.setattr("butter.cli.run_interactive_chat", _fake_chat)
    rc = main(["--workspace", str(tmp_path), "--plain", "chat"])
    assert rc == 0
    assert captured["plain"] is True


def test_permission_panel_forces_terminal_ansi_check(monkeypatch: Any) -> None:
    """Verify forced-terminal Rich emits ESC normally, and 0 ESC under NO_COLOR/--plain."""
    _force_rich_terminal(monkeypatch)
    monkeypatch.delenv("NO_COLOR", raising=False)
    monkeypatch.delenv("BUTTER_PLAIN", raising=False)

    ask = NeedsAsk(
        tool_name="write_file",
        risk=Risk.WRITE,
        preview="--- a/x.py\n+++ b/x.py\n-a\n+b",
        options=("y", "n", "a", "x"),
    )

    # Sanity check: with force_terminal=True and no plain/NO_COLOR, Rich emits ESC bytes
    colored_buf = io.StringIO()
    render_permission_panel(ask, output=colored_buf)
    assert b"\x1b" in colored_buf.getvalue().encode("utf-8")

    # With plain=True -> zero ESC bytes even with forced terminal
    plain_buf = io.StringIO()
    render_permission_panel(ask, output=plain_buf, plain=True)
    assert b"\x1b" not in plain_buf.getvalue().encode("utf-8")
    assert "Permission Required (WRITE)" in plain_buf.getvalue()

    # With NO_COLOR=1 -> zero ESC bytes (not just color-stripped; no bold/dim styles either)
    monkeypatch.setenv("NO_COLOR", "1")
    nocolor_buf = io.StringIO()
    render_permission_panel(ask, output=nocolor_buf)
    assert b"\x1b" not in nocolor_buf.getvalue().encode("utf-8")
    assert "Permission Required (WRITE)" in nocolor_buf.getvalue()


def test_plain_flag_emits_zero_ansi_even_on_forced_tty(
    monkeypatch: Any, tmp_path: Path, capsys: Any
) -> None:
    _force_rich_terminal(monkeypatch)
    monkeypatch.setattr("sys.stdout.isatty", lambda: True)
    assert _should_use_tui(plain=False) is True
    assert _should_use_tui(plain=True) is False

    reg = ToolRegistry()
    reg.register(_PlainWriteTool())
    answers = iter(["y"])
    executor = ToolExecutor(
        reg,
        PermissionEngine(mode="ask"),
        tmp_path,
        prompt_fn=lambda ask: prompt_user_permission(ask, input_fn=lambda _p: next(answers)),
    )
    agent = Agent(
        provider=_PlainFakeProvider(tool_name="write_file"),
        executor=executor,
        config=AgentConfig(max_turns=4),
        workspace_root=tmp_path,
    )
    inputs = iter(["write it", "/expand", "/tools", "/models", "/help", "/unknown_cmd", "exit"])
    rc = run_interactive_chat(agent, input_fn=lambda _p: next(inputs), plain=True)
    assert rc == 0

    captured = capsys.readouterr()
    assert b"\x1b" not in captured.out.encode("utf-8")
    assert b"\x1b" not in captured.err.encode("utf-8")
    assert "[tool] write_file()" in captured.out
    assert "Plain answer." in captured.out
    assert "Permission Required (WRITE)" in captured.out
    assert "wrote f.txt" in captured.out


def test_no_color_emits_zero_ansi_on_forced_tty(
    monkeypatch: Any, tmp_path: Path, capsys: Any
) -> None:
    _force_rich_terminal(monkeypatch)
    monkeypatch.setenv("NO_COLOR", "1")
    monkeypatch.setattr("sys.stdout.isatty", lambda: True)
    assert _should_use_tui(plain=False) is False

    reg = ToolRegistry()
    reg.register(_PlainDummyTool())
    executor = ToolExecutor(reg, PermissionEngine(mode="ask"), tmp_path)
    agent = Agent(
        provider=_PlainFakeProvider(),
        executor=executor,
        config=AgentConfig(max_turns=4),
        workspace_root=tmp_path,
    )
    rc = run_single_task(agent, "check file")
    assert rc == 0
    captured = capsys.readouterr()
    assert b"\x1b" not in captured.out.encode("utf-8")
    assert b"\x1b" not in captured.err.encode("utf-8")
    assert "[tool] read_file()" in captured.out
    assert "Plain answer." in captured.out


def test_plain_env_empty_and_unset_vs_nonempty(monkeypatch: Any) -> None:
    """Empty or unset NO_COLOR/BUTTER_PLAIN must not enable plain mode; any non-empty does."""
    monkeypatch.setattr("sys.stdout.isatty", lambda: True)
    monkeypatch.delenv("NO_COLOR", raising=False)
    monkeypatch.delenv("BUTTER_PLAIN", raising=False)
    assert _is_plain_mode() is False
    assert _should_use_tui() is True

    monkeypatch.setenv("NO_COLOR", "")
    monkeypatch.setenv("BUTTER_PLAIN", "")
    assert _is_plain_mode() is False
    assert _should_use_tui() is True

    for val in ("1", "yes", "0"):
        monkeypatch.setenv("NO_COLOR", val)
        monkeypatch.delenv("BUTTER_PLAIN", raising=False)
        assert _is_plain_mode() is True
        assert _should_use_tui() is False

        monkeypatch.delenv("NO_COLOR", raising=False)
        monkeypatch.setenv("BUTTER_PLAIN", val)
        assert _is_plain_mode() is True
        assert _should_use_tui() is False


def test_butter_plain_env_restored_after_chat_and_exception(
    monkeypatch: Any, tmp_path: Path
) -> None:
    """BUTTER_PLAIN is restored after run_interactive_chat ends normally or via exception."""
    reg = ToolRegistry()
    reg.register(_PlainDummyTool())
    executor = ToolExecutor(reg, PermissionEngine(mode="ask"), tmp_path)
    agent = Agent(
        provider=_PlainFakeProvider(),
        executor=executor,
        config=AgentConfig(max_turns=2),
        workspace_root=tmp_path,
    )

    # Case 1: initially unset, normal exit
    monkeypatch.delenv("BUTTER_PLAIN", raising=False)
    inputs = iter(["exit"])
    assert run_interactive_chat(agent, input_fn=lambda _p: next(inputs), plain=True) == 0
    assert "BUTTER_PLAIN" not in os.environ

    # Case 2: initially set, exception raised inside _run_interactive_chat_impl
    monkeypatch.setenv("BUTTER_PLAIN", "custom")

    def _boom(**_kwargs: Any) -> int:
        assert os.environ.get("BUTTER_PLAIN") == "1"
        raise RuntimeError("simulated crash")

    monkeypatch.setattr("butter.cli._run_interactive_chat_impl", _boom)

    with pytest.raises(RuntimeError, match="simulated crash"):
        run_interactive_chat(agent, plain=True)
    assert os.environ.get("BUTTER_PLAIN") == "custom"
