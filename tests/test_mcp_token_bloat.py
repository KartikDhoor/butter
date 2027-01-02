"""Tests for Block 13H: MCP presets, <=8k tool hiding/BM25 top-3, and token cost."""

from __future__ import annotations

from pathlib import Path

from butter.agent.budget import serialize_tools_for_budget
from butter.agent.loop import Agent, AgentConfig
from butter.agent.prompts import estimate_tokens
from butter.cli import main
from butter.core import Risk, ToolResult
from butter.mcp.presets import (
    add_mcp_preset,
    list_mcp_servers_summary,
    remove_mcp_server,
)
from butter.permissions import PermissionEngine
from butter.permissions.guard import WorkspaceGuard
from butter.tools.base import Tool
from butter.tools.executor import ToolExecutor
from butter.tools.read_tools import ListFilesTool
from butter.tools.registry import ToolRegistry


class _FakeMcpTool(Tool):
    risk = Risk.READ
    max_output_chars = 1000
    parameters = {"type": "object", "properties": {"query": {"type": "string"}}}

    def __init__(self, name: str, desc: str) -> None:
        self.name = name
        self.description = desc
        self.description_short = desc[:120]

    def execute(self, args, context=None) -> ToolResult:
        return ToolResult(ok=True, output="ok")


def test_mcp_presets_cli_add_list_remove(tmp_path: Path, capsys, monkeypatch) -> None:
    # Cancel does not write .butter/mcp.toml
    monkeypatch.setattr("builtins.input", lambda _p="": "n")
    rc_cancel = main(["--workspace", str(tmp_path), "mcp", "add", "fetch"])
    assert rc_cancel == 0
    cancel_out = capsys.readouterr().out
    assert "uvx mcp-server-fetch" in cancel_out
    assert "Cancelled." in cancel_out
    assert not (tmp_path / ".butter" / "mcp.toml").exists()

    # Confirm writes .butter/mcp.toml
    monkeypatch.setattr("builtins.input", lambda _p="": "y")
    rc = main(["--workspace", str(tmp_path), "mcp", "add", "fetch"])
    assert rc == 0
    assert "Added MCP preset 'fetch'" in capsys.readouterr().out

    items = list_mcp_servers_summary(tmp_path)
    assert len(items) == 1
    assert items[0]["name"] == "fetch"

    rc_list = main(["--workspace", str(tmp_path), "mcp", "list"])
    assert rc_list == 0
    assert "fetch" in capsys.readouterr().out

    assert remove_mcp_server(tmp_path, "fetch") is True
    assert list_mcp_servers_summary(tmp_path) == []

    add_mcp_preset(tmp_path, "searxng")
    assert len(list_mcp_servers_summary(tmp_path)) == 1


def test_mcp_hidden_under_8k_bm25_top3_and_token_cost(tmp_path: Path) -> None:
    guard = WorkspaceGuard(tmp_path)
    reg = ToolRegistry()
    reg.register(ListFilesTool(guard))
    for i in range(10):
        topic = "database postgres sql query" if i < 4 else f"calendar event_{i}"
        reg.register(_FakeMcpTool(f"mcp__srv__tool_{i}", f"Handle {topic} operations"))

    exe = ToolExecutor(registry=reg, policy=PermissionEngine(mode="trusted"), guard=guard)
    ag_small = Agent(
        provider=object(),  # type: ignore[arg-type]
        executor=exe,
        config=AgentConfig(context_window_tokens=6144),
    )

    # 0 MCP tools when prompt is unrelated on <=8k
    vis_unrelated = ag_small._visible_tools("hello world")
    assert [t.name for t in vis_unrelated] == ["list_files"]
    tok_0 = estimate_tokens(serialize_tools_for_budget(vis_unrelated, compact=True))

    # Top-3 MCP tools when prompt matches
    vis_match = ag_small._visible_tools("run postgres sql query")
    mcp_names = [t.name for t in vis_match if t.name.startswith("mcp__")]
    assert len(mcp_names) == 3
    tok_3 = estimate_tokens(serialize_tools_for_budget(vis_match, compact=True))

    # All 10 MCP tools when window > 8k (or explicitly enabled)
    ag_large = Agent(
        provider=object(),  # type: ignore[arg-type]
        executor=exe,
        config=AgentConfig(context_window_tokens=32768),
    )
    vis_all = ag_large._visible_tools("hello world")
    assert len([t for t in vis_all if t.name.startswith("mcp__")]) == 10
    tok_10 = estimate_tokens(serialize_tools_for_budget(vis_all, compact=True))

    assert tok_0 < tok_3 < tok_10
