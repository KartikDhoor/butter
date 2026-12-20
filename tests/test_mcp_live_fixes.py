"""Tests for the 5 live MCP fixes (order, dispatch, is_error, parallel, persist)."""

from __future__ import annotations

import time
from contextlib import asynccontextmanager
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from rich.console import Console

from butter.agent import Agent, AgentConfig
from butter.cli import run_interactive_chat
from butter.core import Message, Risk, ToolCall, ToolResult
from butter.mcp import McpEventLoop, McpManager, McpServerConfig, McpStdioClient
from butter.permissions import PermissionEngine
from butter.providers.base import ChatResponse, Provider
from butter.tools import Tool, ToolExecutor, ToolRegistry
from butter.ui import RichRenderer


class _McpStubTool(Tool):
    is_mcp = True
    description = "MCP stub"
    description_short = "MCP stub"
    parameters: dict[str, Any] = {"type": "object", "properties": {}}

    def __init__(self, server_name: str, remote_name: str, risk: Risk) -> None:
        self.server_name = server_name
        self.remote_name = remote_name
        self.name = f"{server_name}__{remote_name}"
        self.risk = risk
        self.calls = 0

    def execute(self, args: dict[str, Any], context: Any = None) -> ToolResult:
        self.calls += 1
        return ToolResult(ok=True, output=f"ran:{self.name}")


class _InactiveCallProvider(Provider):
    name = "fake"
    model = "fake-model"

    def __init__(self, target_tool: str) -> None:
        self.target_tool = target_tool
        self.seen_tool_names: list[list[str]] = []
        self._step = 0

    def chat(
        self,
        messages: list[Message],
        tools: list[Any],
        on_delta: Any = None,
        cancel: Any = None,
    ) -> ChatResponse:
        self.seen_tool_names.append([t.name for t in tools])
        self._step += 1
        if self._step == 1:
            return ChatResponse(
                message=Message(
                    role="assistant",
                    content="",
                    tool_calls=[ToolCall(id="c1", name=self.target_tool, arguments={})],
                ),
                finish_reason="tool_calls",
            )
        return ChatResponse(
            message=Message(role="assistant", content="Done."), finish_reason="stop"
        )


def test_mcp_deterministic_order_and_readonly_default() -> None:
    """Order is (risk, server, tool) regardless of registration order; default is READ only."""
    reg1 = ToolRegistry()
    reg2 = ToolRegistry()
    items = [
        ("z_srv", "write_file", Risk.MCP),
        ("m_srv", "read_b", Risk.READ),
        ("a_srv", "edit_file", Risk.MCP),
        ("a_srv", "read_z", Risk.READ),
        ("m_srv", "read_a", Risk.READ),
    ]
    for srv, name, risk in items:
        reg1.register(_McpStubTool(srv, name, risk))
    for srv, name, risk in reversed(items):
        reg2.register(_McpStubTool(srv, name, risk))

    vis1 = [t.name for t in reg1.for_model(mode="ask", offline=False)]
    vis2 = [t.name for t in reg2.for_model(mode="ask", offline=False)]
    assert vis1 == vis2 == ["a_srv__read_z", "m_srv__read_a", "m_srv__read_b"]

    # Non-readonly MCP tools are excluded by default, but appear in full report order
    active, excluded, _ = reg1.mcp_budget_report(mode="ask", offline=False)
    assert [t.name for t in active] == ["a_srv__read_z", "m_srv__read_a", "m_srv__read_b"]
    assert [t.name for t in excluded] == ["a_srv__edit_file", "z_srv__write_file"]


def test_tools_select_applies_to_schemas_and_blocks_inactive_dispatch(
    tmp_path: Path,
) -> None:
    """After /tools select excludes a tool, schemas omit it and dispatch rejects it."""
    reg = ToolRegistry()
    t_keep = _McpStubTool("fs", "list_dir", Risk.READ)
    t_drop = _McpStubTool("fs", "read_text_file", Risk.READ)
    reg.register(t_keep)
    reg.register(t_drop)

    provider = _InactiveCallProvider(target_tool="fs__read_text_file")
    executor = ToolExecutor(
        reg, PermissionEngine(mode="ask"), tmp_path, prompt_fn=lambda _a: "y"
    )
    agent = Agent(
        provider=provider,
        executor=executor,
        config=AgentConfig(max_turns=3),
        workspace_root=tmp_path,
    )

    p_before = agent.build_system_prompt()
    inputs = iter(["/tools select fs__list_dir", "try calling dropped tool", "/exit"])
    rc = run_interactive_chat(agent, new_session=True, input_fn=lambda _p: next(inputs))
    assert rc == 0

    # Schemas sent to model omitted fs__read_text_file, and system prompt cache invalidated
    assert provider.seen_tool_names[0] == ["fs__list_dir"]
    p_after = agent.build_system_prompt()
    assert p_after != p_before

    # Direct dispatch of inactive tool returned error without executing it
    assert t_drop.calls == 0
    tool_msgs = [m.content for m in agent.messages if m.role == "tool"]
    assert len(tool_msgs) == 1
    assert "not available" in tool_msgs[0]


def test_mcp_is_error_snake_case_and_camel_case() -> None:
    """Both `is_error=True` (mcp SDK Pydantic attr) and `isError=True` map to ok=False."""

    class _FakeSession:
        def __init__(self, payload: Any) -> None:
            self._payload = payload

        async def initialize(self) -> None:
            return None

        async def call_tool(self, _name: str, _args: dict[str, Any]) -> Any:
            return self._payload

    for attr_dict in (
        {"is_error": True, "isError": False, "content": [SimpleNamespace(text="sdk err")]},
        {"is_error": False, "isError": True, "content": [SimpleNamespace(text="json err")]},
    ):
        @asynccontextmanager
        async def _factory(_cfg: McpServerConfig, _env: dict[str, str], ad: Any = attr_dict) -> Any:
            yield _FakeSession(SimpleNamespace(**ad))

        cfg = McpServerConfig(name="demo", command="python")
        with McpEventLoop() as loop:
            client = McpStdioClient(cfg, loop, session_factory=_factory)
            client.connect()
            try:
                res = client.call_tool("x", {})
                assert not res.ok
            finally:
                client.close()


def test_mcp_manager_parallel_connect_and_selection_persistence(tmp_path: Path) -> None:
    """Servers connect in parallel and /tools select persists across sessions."""
    ws = tmp_path / "ws"
    (ws / ".butter").mkdir(parents=True)
    (ws / ".butter" / "mcp.toml").write_text(
        '[servers.s1]\ncommand = "python"\n\n[servers.s2]\ncommand = "python"\n',
        encoding="utf-8",
    )

    class _SlowFakeSession:
        def __init__(self, srv: str) -> None:
            self._srv = srv

        async def initialize(self) -> None:
            import asyncio

            await asyncio.sleep(0.25)

        async def list_tools(self) -> SimpleNamespace:
            return SimpleNamespace(
                tools=[
                    {"name": "read_one", "description": "r", "inputSchema": {}},
                    {"name": "write_one", "description": "w", "inputSchema": {}},
                ]
            )

    @asynccontextmanager
    async def _slow_factory(cfg: McpServerConfig, _env: dict[str, str]) -> Any:
        yield _SlowFakeSession(cfg.name)

    # 1. Parallel connect: two 0.25s servers should finish well under 0.45s
    reg1 = ToolRegistry()
    mgr1 = McpManager(
        ws, session_factory=_slow_factory, global_path=tmp_path / "missing.toml"
    )
    t0 = time.perf_counter()
    try:
        statuses = mgr1.start_all(reg1)
        elapsed = time.perf_counter() - t0
        assert [s.status for s in statuses] == ["connected", "connected"]
        assert elapsed < 0.45
    finally:
        mgr1.close()

    # 2. Persist selection via /tools select and verify reload on a fresh McpManager
    (ws / ".butter" / "mcp.toml").write_text(
        '[servers.s1]\ncommand = "python"\nreadonly_tools = ["read_one"]\n\n'
        '[servers.s2]\ncommand = "python"\nreadonly_tools = ["read_one"]\n',
        encoding="utf-8",
    )
    reg2 = ToolRegistry()
    mgr2 = McpManager(
        ws, session_factory=_slow_factory, global_path=tmp_path / "missing.toml"
    )
    try:
        mgr2.start_all(reg2)
        agent = Agent(
            provider=_InactiveCallProvider(target_tool="s1__read_one"),
            executor=ToolExecutor(reg2, PermissionEngine(mode="ask"), ws),
            config=AgentConfig(max_turns=2),
            workspace_root=ws,
            mcp_manager=mgr2,
        )
        inputs = iter(["/tools select s2__write_one", "/exit"])
        assert run_interactive_chat(agent, new_session=True, input_fn=lambda _p: next(inputs)) == 0
    finally:
        mgr2.close()

    assert (ws / ".butter" / "mcp_selection.json").is_file()

    # Fresh registry + manager restores the persisted selection automatically
    reg3 = ToolRegistry()
    mgr3 = McpManager(
        ws, session_factory=_slow_factory, global_path=tmp_path / "missing.toml"
    )
    try:
        mgr3.start_all(reg3)
        assert [t.name for t in reg3.for_model(mode="ask", offline=False)] == ["s2__write_one"]
    finally:
        mgr3.close()


def test_tools_select_numbering_stays_fixed(tmp_path: Path, capsys: Any) -> None:
    """Selecting item #3 must not move it to #1 on the next /tools select listing."""
    reg = ToolRegistry()
    reg.register(_McpStubTool("fs", "alpha", Risk.MCP))
    reg.register(_McpStubTool("fs", "beta", Risk.MCP))
    reg.register(_McpStubTool("fs", "gamma", Risk.MCP))
    agent = Agent(
        provider=_InactiveCallProvider(target_tool="fs__alpha"),
        executor=ToolExecutor(reg, PermissionEngine(mode="ask"), tmp_path),
        config=AgentConfig(max_turns=2),
        workspace_root=tmp_path,
    )
    inputs = iter(["/tools select 3", "/tools select", "", "/exit"])
    assert run_interactive_chat(agent, new_session=True, input_fn=lambda _p: next(inputs)) == 0
    out = capsys.readouterr().out
    assert "[ ] 1. fs__alpha" in out
    assert "[ ] 2. fs__beta" in out
    assert "[x] 3. fs__gamma" in out


def test_long_error_text_ellipsized_and_folded_in_panel() -> None:
    """Long single-line errors ellipsize in summary and fold cleanly inside Rich panel."""
    console = Console(record=True, width=80, force_terminal=True)
    renderer = RichRenderer(console=console)
    long_err = "E" * 120
    call = ToolCall(id="c1", name="fs__read", arguments={})
    renderer.on_tool_activity(call, ToolResult(ok=False, output=long_err), risk=Risk.MCP)
    out = console.export_text()
    assert "..." in out
    assert "MCP · fs__read (failed)" in out
