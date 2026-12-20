"""Tests for MCP failure isolation, offline disabling, and /mcp restart (Session 5.13)."""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

from butter.agent import Agent, AgentConfig
from butter.cli import run_interactive_chat
from butter.mcp import McpManager, McpServerConfig
from butter.permissions import PermissionEngine
from butter.providers.base import ChatResponse, Provider
from butter.tools import ToolExecutor, ToolRegistry
from tests.test_mcp_client import FIXTURE_SERVER, _fixture_session_factory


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


def test_mcp_manager_failure_isolation_and_offline_block(tmp_path: Path) -> None:
    ws = tmp_path / "ws"
    (ws / ".butter").mkdir(parents=True)
    (ws / ".butter" / "mcp.toml").write_text(
        f'[servers.broken]\ncommand = "python"\nargs = ["missing.py"]\n\n'
        f'[servers.healthy]\ncommand = "{sys.executable.replace(chr(92), "/")}"\n'
        f'args = ["{FIXTURE_SERVER.as_posix()}"]\ntools_allow = ["echo"]\n\n'
        f'[servers.off_srv]\ncommand = "npx"\nenabled = false\n\n'
        f'[servers.net_srv]\ncommand = "npx"\nnetwork = true\n',
        encoding="utf-8",
    )

    spawned: list[str] = []

    def _factory(cfg: McpServerConfig, env: dict[str, str]) -> Any:
        spawned.append(cfg.name)
        if cfg.name == "broken":
            raise RuntimeError("simulated startup crash")
        return _fixture_session_factory(cfg, env)

    reg = ToolRegistry()
    mgr = McpManager(
        ws,
        offline=True,
        session_factory=_factory,
        global_path=tmp_path / "missing_global.toml",
    )
    try:
        statuses = mgr.start_all(reg)
        by_name = {s.name: s for s in statuses}
        assert by_name["broken"].status == "failed"
        assert "simulated startup crash" in (by_name["broken"].error or "")
        assert by_name["healthy"].status == "connected"
        assert by_name["healthy"].tool_names == ("healthy__echo",)
        assert by_name["off_srv"].status == "disabled"
        assert by_name["net_srv"].status == "offline_disabled"

        # net_srv and off_srv must never be spawned
        assert "net_srv" not in spawned
        assert "off_srv" not in spawned
        assert reg.get("healthy__echo") is not None

        status_text = mgr.format_status()
        assert "healthy: connected" in status_text
        assert "broken: failed" in status_text
        assert "net_srv: disabled" in status_text
    finally:
        mgr.close()


def test_mcp_manager_config_error_isolated(tmp_path: Path) -> None:
    ws = tmp_path / "ws"
    (ws / ".butter").mkdir(parents=True)
    (ws / ".butter" / "mcp.toml").write_text("[[[ invalid toml", encoding="utf-8")

    reg = ToolRegistry()
    mgr = McpManager(ws, global_path=tmp_path / "missing.toml")
    assert mgr.start_all(reg) == []
    assert "MCP config error:" in mgr.format_status()


def test_cli_mcp_status_and_restart_command(tmp_path: Path, capsys: Any) -> None:
    ws = tmp_path / "ws"
    (ws / ".butter").mkdir(parents=True)
    (ws / ".butter" / "mcp.toml").write_text(
        f'[servers.demo]\ncommand = "{sys.executable.replace(chr(92), "/")}"\n'
        f'args = ["{FIXTURE_SERVER.as_posix()}"]\ntools_allow = ["echo"]\n',
        encoding="utf-8",
    )

    fail_first = {"flag": True}

    def _flaky_factory(cfg: McpServerConfig, env: dict[str, str]) -> Any:
        if fail_first["flag"]:
            fail_first["flag"] = False
            raise RuntimeError("transient boot failure")
        return _fixture_session_factory(cfg, env)

    reg = ToolRegistry()
    mgr = McpManager(
        ws,
        session_factory=_flaky_factory,
        global_path=tmp_path / "missing.toml",
    )
    mgr.start_all(reg)
    assert mgr.statuses["demo"].status == "failed"

    executor = ToolExecutor(reg, PermissionEngine(mode="ask"), ws)
    agent = Agent(
        provider=_FakeProvider(),
        executor=executor,
        config=AgentConfig(max_turns=2),
        workspace_root=ws,
        mcp_manager=mgr,
    )

    inputs = iter(["/mcp", "/mcp restart nope", "/mcp restart demo", "/mcp restart all", "/exit"])
    rc = run_interactive_chat(agent, new_session=True, input_fn=lambda _p: next(inputs))
    assert rc == 0

    captured = capsys.readouterr()
    assert "demo: failed" in captured.out
    assert "demo: connected (1 tool(s): demo__echo)" in captured.out
    assert "Unknown MCP server 'nope'" in captured.err
    assert reg.get("demo__echo") is not None
