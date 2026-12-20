"""Tests for --plain mode and NO_COLOR zero-ANSI guarantees (Session 5.8)."""

from __future__ import annotations

import io
from pathlib import Path
from typing import Any

from butter.agent import Agent, AgentConfig
from butter.cli import _should_use_tui, create_parser, main, run_interactive_chat, run_single_task
from butter.core import Message, Risk, ToolCall, ToolResult
from butter.permissions import NeedsAsk, PermissionEngine, render_permission_panel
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


class _PlainFakeProvider(Provider):
    name = "fake"
    model = "fake-model"

    def __init__(self) -> None:
        self._step = 0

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
                    tool_calls=[ToolCall(id="t1", name="read_file", arguments={})],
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


def test_plain_flag_emits_zero_ansi_even_on_tty(
    monkeypatch: Any, tmp_path: Path, capsys: Any
) -> None:
    monkeypatch.setattr("sys.stdout.isatty", lambda: True)
    assert _should_use_tui(plain=False) is True
    assert _should_use_tui(plain=True) is False

    reg = ToolRegistry()
    reg.register(_PlainDummyTool())
    executor = ToolExecutor(reg, PermissionEngine(mode="ask"), tmp_path)
    agent = Agent(
        provider=_PlainFakeProvider(),
        executor=executor,
        config=AgentConfig(max_turns=4),
        workspace_root=tmp_path,
    )
    inputs = iter(["check file", "exit"])
    rc = run_interactive_chat(agent, input_fn=lambda _p: next(inputs), plain=True)
    assert rc == 0

    captured = capsys.readouterr()
    assert "\x1b" not in captured.out
    assert "\x1b" not in captured.err
    assert "[tool] read_file()" in captured.out
    assert "Plain answer." in captured.out


def test_no_color_emits_zero_ansi_in_chat_and_permission_panel(
    monkeypatch: Any, tmp_path: Path, capsys: Any
) -> None:
    monkeypatch.setenv("NO_COLOR", "1")
    monkeypatch.setattr("sys.stdout.isatty", lambda: True)
    assert _should_use_tui(plain=False) is False

    buf = io.StringIO()
    ask = NeedsAsk(
        tool_name="write_file",
        risk=Risk.WRITE,
        preview="New file foo.py",
        options=("y", "n", "a", "x"),
    )
    render_permission_panel(ask, output=buf)
    panel_out = buf.getvalue()
    assert "\x1b" not in panel_out
    assert "write_file" in panel_out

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
    assert "\x1b" not in captured.out
    assert "[tool] read_file()" in captured.out
    assert "Plain answer." in captured.out
