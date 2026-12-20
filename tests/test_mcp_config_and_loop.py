"""Tests for MCP config parsing and background event-loop thread (Session 5.10)."""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

from butter.mcp import McpConfigError, McpEventLoop, build_server_env, load_mcp_config


def test_load_mcp_config_missing_and_merge_precedence(tmp_path: Path) -> None:
    ws = tmp_path / "ws"
    ws.mkdir()
    global_cfg = tmp_path / "global_mcp.toml"
    assert load_mcp_config(ws, global_path=global_cfg) == {}

    global_cfg.write_text(
        '[servers.fs]\ncommand = "npx"\nargs = ["-y", "global-fs"]\nenv = ["ALLOWED_VAR"]\n',
        encoding="utf-8",
    )
    proj_dir = ws / ".butter"
    proj_dir.mkdir()
    (proj_dir / "mcp.toml").write_text(
        '[servers.fs]\n'
        'command = "npx"\n'
        'args = ["-y", "@modelcontextprotocol/server-filesystem@1.0.0"]\n'
        'env = ["ALLOWED_VAR"]\n'
        'network = false\n'
        'readonly_tools = ["read_file"]\n'
        'tools_allow = ["read_file", "list_directory"]\n'
        'timeout_seconds = 15\n\n'
        '[servers.web]\n'
        'command = "node"\n'
        'args = ["server.js"]\n'
        'network = true\n'
        'enabled = false\n',
        encoding="utf-8",
    )

    merged = load_mcp_config(ws, global_path=global_cfg)
    assert set(merged.keys()) == {"fs", "web"}
    assert merged["fs"].args == ("-y", "@modelcontextprotocol/server-filesystem@1.0.0")
    assert merged["fs"].readonly_tools == ("read_file",)
    assert merged["fs"].tools_allow == ("read_file", "list_directory")
    assert merged["fs"].timeout_seconds == 15.0
    assert merged["web"].network is True
    assert merged["web"].enabled is False


def test_build_server_env_strips_unlisted_secrets(tmp_path: Path) -> None:
    ws = tmp_path / "ws"
    (ws / ".butter").mkdir(parents=True)
    (ws / ".butter" / "mcp.toml").write_text(
        '[servers.mem]\ncommand = "npx"\nenv = ["ONLY_THIS"]\n',
        encoding="utf-8",
    )
    cfg = load_mcp_config(ws, global_path=tmp_path / "missing.toml")["mem"]
    env = build_server_env(
        cfg,
        environ={
            "ONLY_THIS": "ok",
            "GEMINI_API_KEY": "secret-gemini",
            "TAVILY_API_KEY": "secret-tavily",
        },
    )
    assert env == {"ONLY_THIS": "ok"}


@pytest.mark.parametrize(
    "toml_body",
    [
        "not valid toml [[[",
        '[servers."bad__name"]\ncommand = "npx"\n',
        '[servers.no_cmd]\nargs = ["x"]\n',
        '[servers.bad_args]\ncommand = "npx"\nargs = "not-a-list"\n',
        '[servers.bad_env]\ncommand = "npx"\nenv = 123\n',
        '[servers.bad_enabled]\ncommand = "npx"\nenabled = "yes"\n',
        '[servers.bad_network]\ncommand = "npx"\nnetwork = "true"\n',
        '[servers.bad_timeout]\ncommand = "npx"\ntimeout_seconds = -1\n',
        '[servers.not_table]\n',
    ],
)
def test_load_mcp_config_validation_errors(tmp_path: Path, toml_body: str) -> None:
    ws = tmp_path / "ws"
    (ws / ".butter").mkdir(parents=True)
    (ws / ".butter" / "mcp.toml").write_text(toml_body, encoding="utf-8")
    with pytest.raises(McpConfigError):
        load_mcp_config(ws, global_path=tmp_path / "missing.toml")


def test_mcp_event_loop_lifecycle_and_timeout() -> None:
    async def _add(a: int, b: int) -> int:
        await asyncio.sleep(0.01)
        return a + b

    async def _slow() -> int:
        await asyncio.sleep(2.0)
        return 1

    loop = McpEventLoop()
    with pytest.raises(RuntimeError, match="not running"):
        loop.run(_add(1, 2))

    with loop:
        assert loop.is_running
        # Idempotent start
        loop.start()
        assert loop.run(_add(2, 3), timeout=1.0) == 5
        with pytest.raises(TimeoutError):
            loop.run(_slow(), timeout=0.05)

    assert not loop.is_running
    # Idempotent stop
    loop.stop()
