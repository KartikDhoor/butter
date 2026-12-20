"""Tests for collapsed tool results and /expand command (Session 5.6)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from rich.console import Console

from butter.agent import Agent, AgentConfig
from butter.cli import run_interactive_chat
from butter.core import Message, Risk, ToolCall, ToolResult
from butter.permissions import PermissionEngine
from butter.providers.base import ChatResponse, Provider
from butter.tools import Tool, ToolExecutor, ToolRegistry
from butter.ui import (
    EventBus,
    RichRenderer,
    ToolFinished,
    ToolRequested,
    collapse_lines,
)


class _DummyReadTool(Tool):
    name = "read_file"
    description = "Dummy read"
    description_short = "Dummy read"
    parameters: dict[str, Any] = {"type": "object", "properties": {}}
    risk = Risk.READ

    def __init__(self, output: str) -> None:
        self._output = output

    def execute(self, arguments: dict[str, Any], context: Any) -> ToolResult:
        return ToolResult(ok=True, output=self._output)


class _OneToolThenDoneProvider(Provider):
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
        return ChatResponse(
            message=Message(role="assistant", content="All read."),
            finish_reason="stop",
        )


def test_collapse_lines_threshold() -> None:
    short = "\n".join(f"line {i}" for i in range(1, 16))
    text_short, hidden_short = collapse_lines(short)
    assert hidden_short == 0
    assert text_short == short

    long_text = "\n".join(f"line {i}" for i in range(1, 26))
    text_long, hidden_long = collapse_lines(long_text)
    assert hidden_long == 10
    assert "line 15" in text_long
    assert "line 16" not in text_long
    assert "... (10 more lines; type /expand to view)" in text_long


def test_rich_renderer_collapses_and_expands_with_masking() -> None:
    console = Console(record=True, width=80, force_terminal=True)
    secret = "sk-expand-secret-987654321"
    renderer = RichRenderer(console=console, extra_secrets=(secret,))
    bus = EventBus()
    bus.subscribe(renderer.on_event)

    assert not renderer.expand_last()
    assert "No tool output to expand." in console.export_text()

    lines = [f"row {i}" for i in range(1, 26)]
    lines[19] = f"row 20 {secret}"
    call = ToolCall(id="c1", name="read_file", arguments={"path": "big.txt"})
    bus.emit(ToolRequested(call=call, risk=Risk.READ))
    bus.emit(ToolFinished(call=call, result=ToolResult(ok=True, output="\n".join(lines))))

    collapsed_out = console.export_text()
    assert "row 15" in collapsed_out
    assert "row 16" not in collapsed_out
    assert "10 more lines; type /expand to view" in collapsed_out

    assert renderer.expand_last()
    expanded_out = console.export_text()
    assert "row 25" in expanded_out
    assert "[expanded]" in expanded_out
    assert secret not in expanded_out
    assert "***REDACTED***" in expanded_out


def test_cli_expand_slash_command(tmp_path: Path, capsys: Any) -> None:
    long_output = "\n".join(f"item {i}" for i in range(1, 26))
    reg = ToolRegistry()
    reg.register(_DummyReadTool(long_output))
    engine = PermissionEngine(mode="ask")
    executor = ToolExecutor(reg, engine, tmp_path)
    agent = Agent(
        provider=_OneToolThenDoneProvider(),
        executor=executor,
        config=AgentConfig(max_turns=4),
        workspace_root=tmp_path,
    )

    inputs = iter(["/expand", "read it", "/expand", "exit"])
    rc = run_interactive_chat(agent, input_fn=lambda _prompt: next(inputs))
    assert rc == 0

    out = capsys.readouterr().out
    assert "No tool output to expand." in out
    assert "read_file (ok) [expanded]" in out
    assert "item 25" in out
