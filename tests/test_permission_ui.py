"""Unit tests for permission prompt UI and ToolExecutor/Agent/CLI integration (Session 2.2)."""

from __future__ import annotations

import io
import sys
import types
from pathlib import Path
from typing import Any

import pytest

from butter.agent import Agent, AgentConfig
from butter.cli import build_agent
from butter.core import Message, Risk, ToolCall, ToolResult
from butter.permissions import (
    NeedsAsk,
    PermissionEngine,
    WorkspaceGuard,
    format_plain_panel,
    prompt_user_permission,
    render_permission_panel,
)
from butter.providers import FakeProvider
from butter.tools import Tool, ToolExecutor, ToolRegistry, create_default_registry


class DummyWriteTool(Tool):
    """Dummy Risk.WRITE tool for testing interactive permission prompts."""

    name = "dummy_write"
    description = "Write text to a file inside the workspace (test dummy)."
    description_short = "Write text to a file (dummy)."
    risk = Risk.WRITE
    path_parameters = ("path",)
    max_output_chars = 2000
    parameters = {
        "type": "object",
        "properties": {
            "path": {"type": "string"},
            "content": {"type": "string"},
        },
        "required": ["path", "content"],
    }

    def __init__(self) -> None:
        self.executed_calls: list[dict[str, Any]] = []

    def execute(self, args: dict[str, Any], context: Any = None) -> ToolResult:
        self.executed_calls.append(dict(args))
        return ToolResult(ok=True, output=f"Wrote {args['path']}", changed_files=[args["path"]])


# ---------------------------------------------------------------------------
# Prompt UI formatting & input validation
# ---------------------------------------------------------------------------


def test_format_plain_panel_contains_tool_risk_preview_reason_and_choices() -> None:
    ask = NeedsAsk(
        tool_name="dummy_write",
        risk=Risk.WRITE,
        preview="dummy_write(path='app.py')",
        options=("y", "n", "a", "e", "x"),
    )
    rendered = format_plain_panel(ask)
    assert "dummy_write" in rendered
    assert "write" in rendered
    assert "dummy_write(path='app.py')" in rendered
    assert "Confirmation required for write tool." in rendered
    assert "[y] allow once" in rendered
    assert "[n] deny" in rendered
    assert "[a] always allow" in rendered
    assert "[x] deny and stop" in rendered


def test_prompt_user_permission_sensitive_file_omits_and_rejects_always_option() -> None:
    ask = NeedsAsk(
        tool_name="read_file",
        risk=Risk.READ,
        preview="read_file(path='.env')",
        options=("y", "n", "e", "x"),
        warning="Sensitive file access requires explicit approval: .env",
    )
    out = io.StringIO()
    answers = iter(["a", "invalid", "n"])
    choice = prompt_user_permission(ask, input_fn=lambda _: next(answers), output=out)

    text = out.getvalue()
    assert choice == "n"
    assert "Sensitive file access requires explicit approval: .env" in text
    assert "[y] allow once" in text
    assert "[n] deny" in text
    assert "[x] deny and stop" in text
    assert "disabled for this sensitive action" in text
    assert "Invalid choice 'invalid'" in text


def test_needs_ask_options_match_part2_spec_set() -> None:
    """Verify NeedsAsk.options matches Part 2 Section 7.2 ('y','n','a','e','x')."""
    engine = PermissionEngine(mode="ask")
    write_tool = DummyWriteTool()
    ask = engine.decide(write_tool, {"path": "app.py"})
    assert isinstance(ask, NeedsAsk)
    assert ask.options == ("y", "n", "a", "e", "x")

    sensitive_ask = engine.decide(write_tool, {"path": ".env"})
    assert isinstance(sensitive_ask, NeedsAsk)
    assert sensitive_ask.options == ("y", "n", "e", "x")


def test_prompt_user_permission_handles_keyboard_interrupt_and_eof() -> None:
    ask = NeedsAsk(tool_name="dummy_write", risk=Risk.WRITE, preview="dummy_write(path='a.py')")
    out = io.StringIO()

    def raise_kb(_: str) -> str:
        raise KeyboardInterrupt

    def raise_eof(_: str) -> str:
        raise EOFError

    assert prompt_user_permission(ask, input_fn=raise_kb, output=out) == "x"
    assert prompt_user_permission(ask, input_fn=raise_eof, output=out) == "n"


def test_render_permission_panel_uses_rich_when_available(monkeypatch: Any) -> None:
    printed: list[Any] = []

    class FakePanel:
        def __init__(self, body: str, title: str, border_style: str) -> None:
            self.body = body
            self.title = title
            self.border_style = border_style

    class FakeConsole:
        def __init__(self, file: Any, highlight: bool) -> None:
            self.file = file

        def print(self, panel: FakePanel) -> None:
            printed.append(panel)

    rich_mod = types.ModuleType("rich")
    rich_console = types.ModuleType("rich.console")
    rich_panel = types.ModuleType("rich.panel")
    rich_markup = types.ModuleType("rich.markup")
    rich_console.Console = FakeConsole  # type: ignore[attr-defined]
    rich_panel.Panel = FakePanel  # type: ignore[attr-defined]
    rich_markup.escape = lambda text: text.replace("[", "\\[")  # type: ignore[attr-defined]

    monkeypatch.setitem(sys.modules, "rich", rich_mod)
    monkeypatch.setitem(sys.modules, "rich.console", rich_console)
    monkeypatch.setitem(sys.modules, "rich.panel", rich_panel)
    monkeypatch.setitem(sys.modules, "rich.markup", rich_markup)

    ask = NeedsAsk(tool_name="dummy_write", risk=Risk.WRITE, preview="dummy_write(path='x.py')")
    out = io.StringIO()
    render_permission_panel(ask, output=out)

    assert len(printed) == 1
    assert printed[0].title == "Permission Required (WRITE)"
    assert printed[0].border_style == "yellow"
    assert "dummy_write" in printed[0].body


def test_render_permission_panel_plain_fallback_shows_choice_labels(monkeypatch: Any) -> None:
    monkeypatch.setitem(sys.modules, "rich.console", None)
    monkeypatch.setitem(sys.modules, "rich.panel", None)
    monkeypatch.setitem(sys.modules, "rich.markup", None)

    rich_ask = NeedsAsk(
        tool_name="dummy_write",
        risk=Risk.WRITE,
        preview="dummy_write(path='a.py')",
        options=("y", "n", "a", "e", "x"),
    )
    out = io.StringIO()
    render_permission_panel(rich_ask, output=out)
    text = out.getvalue()
    assert "| Choices: [y] allow once  [n] deny  [a] always allow  [x] deny and stop" in text

    sensitive_ask = NeedsAsk(
        tool_name="read_file",
        risk=Risk.READ,
        preview="read_file(path='.env')",
        options=("y", "n", "e", "x"),
        warning="Sensitive file access requires explicit approval: .env",
    )
    out_sensitive = io.StringIO()
    render_permission_panel(sensitive_ask, output=out_sensitive)
    text_sensitive = out_sensitive.getvalue()
    assert "| Choices: [y] allow once  [n] deny  [x] deny and stop" in text_sensitive
    assert "[a] always allow" not in text_sensitive


def test_render_permission_panel_rich_shows_choice_labels_literally() -> None:
    pytest.importorskip("rich")

    ask = NeedsAsk(
        tool_name="dummy_write",
        risk=Risk.WRITE,
        preview="dummy_write(path='[x].py')",
        options=("y", "n", "a", "e", "x"),
        warning="Reason with [markup] brackets.",
    )
    out = io.StringIO()
    render_permission_panel(ask, output=out)
    text = out.getvalue()
    assert "Permission Required (WRITE)" in text
    assert "[y] allow once" in text
    assert "[n] deny" in text
    assert "[a] always allow" in text
    assert "[x] deny and stop" in text
    assert "dummy_write(path='[x].py')" in text
    assert "Reason with [markup] brackets." in text

    sensitive_ask = NeedsAsk(
        tool_name="read_file",
        risk=Risk.READ,
        preview="read_file(path='.env')",
        options=("y", "n", "e", "x"),
        warning="Sensitive file access requires explicit approval: .env",
    )
    out_sensitive = io.StringIO()
    render_permission_panel(sensitive_ask, output=out_sensitive)
    text_sensitive = out_sensitive.getvalue()
    assert "[y] allow once" in text_sensitive
    assert "[n] deny" in text_sensitive
    assert "[x] deny and stop" in text_sensitive
    assert "[a] always allow" not in text_sensitive


# ---------------------------------------------------------------------------
# Executor & Agent integration
# ---------------------------------------------------------------------------


def test_executor_prompts_and_handles_y_n_a_and_no_prompt_fn(tmp_path: Path) -> None:
    guard = WorkspaceGuard(tmp_path)
    registry = ToolRegistry()
    write_tool = DummyWriteTool()
    registry.register(write_tool)
    engine = PermissionEngine(mode="ask")

    # 1. No prompt_fn -> clean denial
    exec_no_prompt = ToolExecutor(registry=registry, policy=engine, guard=guard, prompt_fn=None)
    res_none = exec_no_prompt.run("dummy_write", {"path": "a.py", "content": "1"})
    assert res_none.ok is False
    assert "no interactive prompt handler" in res_none.output
    assert len(write_tool.executed_calls) == 0

    # 2. [n] denies cleanly
    prompts_seen: list[NeedsAsk] = []

    def deny_fn(ask: NeedsAsk) -> Any:
        prompts_seen.append(ask)
        return "n"

    exec_interactive = ToolExecutor(
        registry=registry, policy=engine, guard=guard, prompt_fn=deny_fn
    )
    res_deny = exec_interactive.run("dummy_write", {"path": "a.py", "content": "1"})
    assert res_deny.ok is False
    assert "Permission denied for tool 'dummy_write'" in res_deny.output
    assert len(prompts_seen) == 1
    assert len(write_tool.executed_calls) == 0

    # 3. [y] allows once; second call prompts again
    choices = iter(["y", "a"])
    exec_interactive.prompt_fn = lambda ask: next(choices)
    res_y = exec_interactive.run("dummy_write", {"path": "a.py", "content": "1"})
    assert res_y.ok is True
    assert len(write_tool.executed_calls) == 1

    # 4. [a] allows and records session grant -> third call does NOT prompt
    res_a = exec_interactive.run("dummy_write", {"path": "b.py", "content": "2"})
    assert res_a.ok is True
    exec_interactive.prompt_fn = lambda _: (_ for _ in ()).throw(
        AssertionError("Should not prompt after [a] grant")
    )
    res_granted = exec_interactive.run("dummy_write", {"path": "c.py", "content": "3"})
    assert res_granted.ok is True
    assert len(write_tool.executed_calls) == 3


def test_executor_sensitive_file_never_offers_always_even_with_grant(tmp_path: Path) -> None:
    guard = WorkspaceGuard(tmp_path)
    (tmp_path / ".env").write_text("SECRET=123\n", encoding="utf-8")
    registry = create_default_registry(guard=guard)
    engine = PermissionEngine(mode="trusted")

    seen_asks: list[NeedsAsk] = []

    def prompt_fn(ask: NeedsAsk) -> Any:
        seen_asks.append(ask)
        return "n"

    executor = ToolExecutor(registry=registry, policy=engine, guard=guard, prompt_fn=prompt_fn)
    res = executor.run("read_file", {"path": ".env"})

    assert res.ok is False
    assert len(seen_asks) == 1
    assert "a" not in seen_asks[0].options
    assert seen_asks[0].warning is not None


def test_agent_stops_cleanly_when_user_chooses_x(tmp_path: Path) -> None:
    guard = WorkspaceGuard(tmp_path)
    registry = ToolRegistry()
    write_tool = DummyWriteTool()
    registry.register(write_tool)
    engine = PermissionEngine(mode="ask")

    executor = ToolExecutor(
        registry=registry,
        policy=engine,
        guard=guard,
        prompt_fn=lambda _: "x",
    )
    provider = FakeProvider(
        responses=[
            Message(
                role="assistant",
                content="",
                tool_calls=[
                    ToolCall(
                        id="c1",
                        name="dummy_write",
                        arguments={"path": "out.py", "content": "x"},
                    )
                ],
            ),
            Message(role="assistant", content="Should not be called after [x]."),
        ]
    )
    agent = Agent(
        provider=provider,
        executor=executor,
        config=AgentConfig(),
        workspace_root=tmp_path,
    )

    result = agent.run("Write out.py")
    assert result.finish_reason == "cancelled"
    assert "Stopped by user" in result.text
    assert len(write_tool.executed_calls) == 0
    assert len(provider.recorded_calls) == 1


def test_cli_build_agent_wires_permission_engine_and_prompt_fn(tmp_path: Path) -> None:
    provider = FakeProvider(responses=["done"])
    agent = build_agent(
        workspace_path=tmp_path,
        provider=provider,
        prompt_fn=lambda _: "n",
    )
    assert isinstance(agent.executor.policy, PermissionEngine)
    assert agent.executor.prompt_fn is not None
