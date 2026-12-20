"""Tests for the SlashCommandRegistry and all 19 Part 2 slash commands (Session 5.9)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from butter.agent import Agent, AgentConfig
from butter.cli import LiveSession, run_interactive_chat
from butter.core import Message, Risk, ToolResult
from butter.permissions import PermissionEngine
from butter.providers.base import ChatResponse, Provider
from butter.session import AuditLogger, SessionStore
from butter.tools import Tool, ToolExecutor, ToolRegistry
from butter.ui import SlashCommandRegistry

PART2_19_COMMANDS = (
    "/help",
    "/tools",
    "/rules",
    "/rule",
    "/remember",
    "/mode",
    "/provider",
    "/model",
    "/models",
    "/mcp",
    "/config",
    "/context",
    "/compact",
    "/clear",
    "/resume",
    "/sessions",
    "/undo",
    "/expand",
    "/log",
    "/exit",
)


class _ReadOnlyTool(Tool):
    name = "read_file"
    description = "Read a file"
    description_short = "Read a file"
    parameters: dict[str, Any] = {"type": "object", "properties": {}}
    risk = Risk.READ

    def execute(self, arguments: dict[str, Any], context: Any) -> ToolResult:
        return ToolResult(ok=True, output="ok")


class _WriteTool(Tool):
    name = "write_file"
    description = "Write a file"
    description_short = "Write a file"
    parameters: dict[str, Any] = {"type": "object", "properties": {}}
    risk = Risk.WRITE

    def execute(self, arguments: dict[str, Any], context: Any) -> ToolResult:
        return ToolResult(ok=True, output="ok")


class _FakeProvider(Provider):
    name = "ollama"
    model = "qwen2.5-coder:3b"

    def chat(
        self,
        messages: list[Message],
        tools: list[Any],
        on_delta: Any = None,
        cancel: Any = None,
    ) -> ChatResponse:
        return ChatResponse(message=Message(role="assistant", content="ok"), finish_reason="stop")


def test_slash_command_registry_unit() -> None:
    reg = SlashCommandRegistry()
    seen: list[str] = []
    reg.register("ping", "/ping [arg]", "Ping test", lambda arg: seen.append(arg) or None)
    reg.register("/bye", "/bye", "Exit test", lambda _arg: False)

    assert reg.names() == ("/ping", "/bye")
    assert len(reg.specs()) == 2
    assert "Ping test" in reg.format_help()

    assert reg.dispatch("plain text") == (False, False)
    assert reg.dispatch("/unknown") == (False, False)
    assert reg.dispatch("/PING hello") == (True, False)
    assert seen == ["hello"]
    assert reg.dispatch("/bye") == (True, True)


def test_cli_help_tools_models_mcp_and_log(tmp_path: Path, capsys: Any) -> None:
    reg = ToolRegistry()
    reg.register(_ReadOnlyTool())
    reg.register(_WriteTool())
    audit = AuditLogger(tmp_path, session_id="audit_59")
    audit.log_event("test_event", {"ok": True})
    executor = ToolExecutor(reg, PermissionEngine(mode="ask"), tmp_path, audit_logger=audit)
    agent = Agent(
        provider=_FakeProvider(),
        executor=executor,
        config=AgentConfig(max_turns=3),
        workspace_root=tmp_path,
    )

    inputs = iter(
        [
            "/help",
            "/tools",
            "/mode plan",
            "/tools",
            "/models",
            "/mcp",
            "/log",
            "/exit",
        ]
    )
    rc = run_interactive_chat(agent, new_session=True, input_fn=lambda _p: next(inputs))
    assert rc == 0

    out = capsys.readouterr().out
    for cmd in PART2_19_COMMANDS:
        assert cmd in out

    # In ask mode both tools appear; after /mode plan write_file is hidden
    assert "Active tools (2):" in out
    assert "Active tools (1):" in out
    assert "Active model: qwen2.5-coder:3b" in out
    assert "qwen2.5-coder:7b" in out
    assert "No MCP servers configured." in out
    assert "audit_59.log" in out
    assert "TEST_EVENT" in out


def test_cli_resume_slash_command_and_workspace_guard(tmp_path: Path, capsys: Any) -> None:
    ws1 = tmp_path / "ws1"
    ws2 = tmp_path / "ws2"
    ws1.mkdir()
    ws2.mkdir()

    store1 = SessionStore(workspace=ws1)
    saved_id = store1.create_session_id()
    LiveSession(
        store1,
        saved_id,
        provider="ollama",
        model="qwen2.5-coder:3b",
    ).rewrite(
        [
            Message(role="user", content="earlier question"),
            Message(role="assistant", content="earlier answer"),
        ]
    )

    store2 = SessionStore(workspace=ws2)
    other_id = store2.create_session_id()
    LiveSession(
        store2,
        other_id,
        provider="ollama",
        model="qwen2.5-coder:3b",
    ).rewrite([Message(role="user", content="other workspace")])

    reg = ToolRegistry()
    reg.register(_ReadOnlyTool())
    executor = ToolExecutor(reg, PermissionEngine(mode="ask"), ws1)
    agent = Agent(
        provider=_FakeProvider(),
        executor=executor,
        config=AgentConfig(max_turns=3),
        workspace_root=ws1,
    )

    inputs = iter(
        [
            "/resume",
            f"/resume {other_id}",
            "/resume nonexistent_id",
            f"/resume {saved_id}",
            "/exit",
        ]
    )
    rc = run_interactive_chat(
        agent,
        session_store=store1,
        new_session=True,
        input_fn=lambda _p: next(inputs),
    )
    assert rc == 0

    captured = capsys.readouterr()
    assert "Usage: /resume <id>" in captured.out
    assert f"Resumed session {saved_id} (2 messages)." in captured.out
    assert "Domain grants:" in captured.out
    assert "Error:" in captured.err
    assert len(agent.messages) == 2
    assert agent.messages[0].content == "earlier question"
