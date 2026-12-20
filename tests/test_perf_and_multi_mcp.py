"""Tests for multi-server MCP e2e (5.15) and --profile / hotspot optimizations (5.16)."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path
from typing import Any

from butter.agent import Agent, AgentConfig
from butter.cli import create_parser, main
from butter.core import UNTRUSTED_BEGIN, Message, ToolCall
from butter.mcp import McpManager
from butter.permissions import PermissionEngine
from butter.providers.base import ChatResponse, Provider
from butter.rules import RulesLoader
from butter.tools import ToolExecutor, ToolRegistry
from tests.test_mcp_client import FIXTURE_SERVER, _fixture_session_factory


class _MultiMcpProvider(Provider):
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
                    tool_calls=[
                        ToolCall(id="c1", name="fs__echo", arguments={"text": "from-fs"}),
                        ToolCall(id="c2", name="mem__read_note", arguments={}),
                    ],
                ),
                finish_reason="tool_calls",
            )
        return ChatResponse(
            message=Message(role="assistant", content="Both MCP servers worked."),
            finish_reason="stop",
        )


def test_two_mcp_servers_end_to_end(tmp_path: Path) -> None:
    """Session 5.15 automated check: two concurrent stdio MCP servers via McpManager + Agent."""
    ws = tmp_path / "ws"
    (ws / ".butter").mkdir(parents=True)
    srv_path = FIXTURE_SERVER.as_posix()
    py_exe = sys.executable.replace("\\", "/")
    (ws / ".butter" / "mcp.toml").write_text(
        f'[servers.fs]\ncommand = "{py_exe}"\nargs = ["{srv_path}"]\n'
        f'tools_allow = ["echo"]\nreadonly_tools = ["echo"]\n\n'
        f'[servers.mem]\ncommand = "{py_exe}"\nargs = ["{srv_path}"]\n'
        f'tools_allow = ["read_note"]\nreadonly_tools = ["read_note"]\n',
        encoding="utf-8",
    )

    reg = ToolRegistry()
    mgr = McpManager(
        ws,
        session_factory=_fixture_session_factory,
        global_path=tmp_path / "missing.toml",
    )
    try:
        statuses = mgr.start_all(reg)
        assert [s.status for s in statuses] == ["connected", "connected"]
        prompts: list[str] = []
        executor = ToolExecutor(
            reg,
            PermissionEngine(mode="ask"),
            ws,
            prompt_fn=lambda ask: prompts.append(ask.tool_name) or "y",
        )
        agent = Agent(
            provider=_MultiMcpProvider(),
            executor=executor,
            config=AgentConfig(max_turns=4),
            workspace_root=ws,
            mcp_manager=mgr,
        )
        res = agent.run("Call both MCP servers")
        assert res.finish_reason == "done"
        assert "Both MCP servers worked." in res.text
        assert prompts == ["fs__echo", "mem__read_note"]
        tool_msgs = [m.content for m in res.messages if m.role == "tool"]
        assert len(tool_msgs) == 2
        assert UNTRUSTED_BEGIN in tool_msgs[0]
        assert "echo:from-fs" in tool_msgs[0]
        assert UNTRUSTED_BEGIN in tool_msgs[1]
        assert "note-content" in tool_msgs[1]
    finally:
        mgr.close()


def test_lazy_imports_for_openai_and_bs4() -> None:
    """Importing butter.cli must not eagerly import openai or bs4."""
    code = (
        "import sys; import butter.cli; "
        "assert 'openai' not in sys.modules, 'openai imported eagerly'; "
        "assert 'bs4' not in sys.modules, 'bs4 imported eagerly'; "
        "print('lazy-ok')"
    )
    proc = subprocess.run(
        [sys.executable, "-c", code],
        capture_output=True,
        text=True,
        check=True,
    )
    assert "lazy-ok" in proc.stdout


def test_system_prompt_cache_and_invalidation(tmp_path: Path) -> None:
    reg = ToolRegistry()
    executor = ToolExecutor(reg, PermissionEngine(mode="ask"), tmp_path)
    rules = RulesLoader(workspace_root=tmp_path)
    agent = Agent(
        provider=_MultiMcpProvider(),
        executor=executor,
        config=AgentConfig(max_turns=2),
        workspace_root=tmp_path,
        rules_loader=rules,
    )
    p1 = agent.build_system_prompt()
    p2 = agent.build_system_prompt()
    assert p1 is p2

    rules.add_session_rule("Always verify edge cases.")
    p3 = agent.build_system_prompt()
    assert p3 != p1
    assert "Always verify edge cases." in p3


def test_cli_profile_flag_emits_timings(
    monkeypatch: Any, tmp_path: Path, capsys: Any
) -> None:
    args = create_parser().parse_args(["--profile", "chat"])
    assert args.profile is True

    monkeypatch.setattr("butter.cli.run_interactive_chat", lambda *_a, **_kw: 0)
    rc = main(["--workspace", str(tmp_path), "--profile", "chat"])
    assert rc == 0
    err = capsys.readouterr().err
    assert "[profile] config=" in err
    assert "build_agent=" in err
    assert "total=" in err
