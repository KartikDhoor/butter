"""Tests for the 16-tool budget (10 built-ins + 6 MCP) and /tools select UI (Session 5.14)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from butter.agent import Agent, AgentConfig
from butter.cli import run_interactive_chat
from butter.core import Risk, ToolResult
from butter.permissions import PermissionEngine
from butter.providers.base import ChatResponse, Provider
from butter.tools import MAX_MCP_TOOLS, MAX_TOTAL_TOOLS, Tool, ToolExecutor, ToolRegistry


class _FakeBuiltin(Tool):
    description = "Built-in"
    description_short = "Built-in"
    parameters: dict[str, Any] = {"type": "object", "properties": {}}
    risk = Risk.READ

    def __init__(self, name: str) -> None:
        self.name = name

    def execute(self, args: dict[str, Any], context: Any = None) -> ToolResult:
        return ToolResult(ok=True, output="ok")


class _FakeMcpTool(Tool):
    is_mcp = True
    description = "MCP tool"
    description_short = "MCP tool"
    parameters: dict[str, Any] = {"type": "object", "properties": {}}
    risk = Risk.READ

    def __init__(self, name: str) -> None:
        self.name = name

    def execute(self, args: dict[str, Any], context: Any = None) -> ToolResult:
        return ToolResult(ok=True, output="ok")


class _FakeProvider(Provider):
    name = "fake"
    model = "fake-model"

    def chat(
        self,
        messages: list[Any],
        tools: list[Any],
        on_delta: Any = None,
        cancel: Any = None,
    ) -> ChatResponse:
        return ChatResponse(message=messages[-1], finish_reason="stop")


def _make_budget_registry() -> ToolRegistry:
    reg = ToolRegistry()
    for i in range(1, 11):
        reg.register(_FakeBuiltin(f"builtin_{i}"))
    for i in range(1, 9):
        reg.register(_FakeMcpTool(f"srv__t{i}"))
    return reg


def test_registry_16_tool_budget_and_mcp_selection() -> None:
    reg = _make_budget_registry()
    visible = reg.for_model(mode="ask", offline=False)
    assert len(visible) == MAX_TOTAL_TOOLS == 16
    active_mcp, excluded_mcp, slots = reg.mcp_budget_report(mode="ask", offline=False)
    assert slots == MAX_MCP_TOOLS == 6
    assert [t.name for t in active_mcp] == [f"srv__t{i}" for i in range(1, 7)]
    assert [t.name for t in excluded_mcp] == ["srv__t7", "srv__t8"]

    reg.set_mcp_selection(["srv__t7", "srv__t8"])
    assert reg.mcp_selection() == {"srv__t7", "srv__t8"}
    visible2 = reg.for_model(mode="ask", offline=False)
    assert len(visible2) == 12
    assert [t.name for t in visible2 if getattr(t, "is_mcp", False)] == ["srv__t7", "srv__t8"]

    reg.set_mcp_selection(None)
    assert reg.mcp_selection() is None
    assert len(reg.for_model(mode="ask", offline=False)) == 16


def test_cli_tools_select_interactive_and_cap(tmp_path: Path, capsys: Any) -> None:
    reg = _make_budget_registry()
    executor = ToolExecutor(reg, PermissionEngine(mode="ask"), tmp_path)
    agent = Agent(
        provider=_FakeProvider(),
        executor=executor,
        config=AgentConfig(max_turns=2),
        workspace_root=tmp_path,
    )

    inputs = iter(
        [
            "/tools",
            "/tools select",
            "7,8",
            "/tools select 1,2,3,4,5,6,7",
            "/tools select none",
            "/tools select all",
            "/exit",
        ]
    )
    rc = run_interactive_chat(agent, new_session=True, input_fn=lambda _p: next(inputs))
    assert rc == 0

    out = capsys.readouterr().out
    assert "MCP budget: 6/6 slots active (2 excluded). Use /tools select to choose." in out
    assert "Selected 2/6 MCP tool(s): srv__t7, srv__t8" in out
    assert "capped selection to 6 MCP slots (dropped 1)" in out
    assert "Disabled all MCP tools for model exposure (0 active)." in out
    assert "Selected 6/6 MCP tool(s): srv__t1, srv__t2, srv__t3, srv__t4, srv__t5, srv__t6" in out
