"""Tests for MCP stdio client, list_tools, and Butter tool conversion (Session 5.11)."""

from __future__ import annotations

import asyncio
import json
import sys
from contextlib import asynccontextmanager
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from butter.core import Risk
from butter.mcp import (
    McpEventLoop,
    McpSdkMissingError,
    McpServerConfig,
    McpStdioClient,
)
from butter.permissions import NeedsAsk, PermissionEngine

FIXTURE_SERVER = Path(__file__).parent / "fixtures" / "mcp_test_server.py"


class _SubprocessJsonRpcSession:
    """Minimal stdio JSON-RPC session driving tests/fixtures/mcp_test_server.py."""

    def __init__(self, proc: asyncio.subprocess.Process) -> None:
        self._proc = proc
        self._next_id = 0

    async def _rpc(self, method: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
        self._next_id += 1
        req = {"jsonrpc": "2.0", "id": self._next_id, "method": method, "params": params or {}}
        assert self._proc.stdin is not None
        assert self._proc.stdout is not None
        self._proc.stdin.write((json.dumps(req) + "\n").encode("utf-8"))
        await self._proc.stdin.drain()
        line = await self._proc.stdout.readline()
        return dict(json.loads(line.decode("utf-8")))

    async def initialize(self) -> dict[str, Any]:
        resp = await self._rpc("initialize", {"clientInfo": {"name": "butter-test"}})
        return dict(resp["result"])

    async def list_tools(self) -> SimpleNamespace:
        resp = await self._rpc("tools/list")
        return SimpleNamespace(tools=resp["result"]["tools"])

    async def call_tool(self, name: str, arguments: dict[str, Any]) -> SimpleNamespace:
        resp = await self._rpc("tools/call", {"name": name, "arguments": arguments})
        res = resp["result"]
        content = [SimpleNamespace(text=item["text"]) for item in res.get("content", [])]
        return SimpleNamespace(isError=res.get("isError", False), content=content)


@asynccontextmanager
async def _fixture_session_factory(server: McpServerConfig, env: dict[str, str]) -> Any:
    proc = await asyncio.create_subprocess_exec(
        server.command,
        *server.args,
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
        env=env,
    )
    try:
        yield _SubprocessJsonRpcSession(proc)
    finally:
        if proc.stdin is not None:
            proc.stdin.close()
        if proc.returncode is None:
            proc.terminate()
            await proc.wait()


def test_missing_mcp_sdk_raises_friendly_error(monkeypatch: Any) -> None:
    def _no_mcp(name: str) -> Any:
        raise ImportError(name)

    monkeypatch.setattr("butter.mcp.client.importlib.import_module", _no_mcp)
    cfg = McpServerConfig(name="fs", command="npx", args=("-y", "server-fs"))
    loop = McpEventLoop()
    client = McpStdioClient(cfg, loop)
    try:
        with pytest.raises(McpSdkMissingError, match='pip install "butter\\[mcp\\]"'):
            client.connect()
    finally:
        loop.stop()


def test_stdio_client_connect_list_tools_env_isolation_and_permissions(
    monkeypatch: Any, tmp_path: Path
) -> None:
    monkeypatch.setenv("ALLOWED_VAR", "yes-allowed")
    monkeypatch.setenv("GEMINI_API_KEY", "super-secret-do-not-leak")

    cfg = McpServerConfig(
        name="demo",
        command=sys.executable,
        args=(str(FIXTURE_SERVER),),
        env_allowlist=("ALLOWED_VAR",),
        network=False,
        readonly_tools=("read_note",),
    )

    with McpEventLoop() as loop:
        client = McpStdioClient(cfg, loop, session_factory=_fixture_session_factory)
        client.connect()
        try:
            tools = client.to_butter_tools()
            by_name = {t.name: t for t in tools}
            assert set(by_name.keys()) == {
                "demo__echo",
                "demo__read_note",
                "demo__env_dump",
                "demo__slow_tool",
                "demo__big_output",
            }
            assert by_name["demo__echo"].risk == Risk.MCP
            assert by_name["demo__read_note"].risk == Risk.READ
            assert by_name["demo__echo"].untrusted is True

            res_echo = by_name["demo__echo"].execute({"text": "hi"}, None)
            assert res_echo.ok and res_echo.output == "echo:hi"

            # Verify child subprocess received ONLY ALLOWED_VAR, not GEMINI_API_KEY
            res_env = by_name["demo__env_dump"].execute({}, None)
            assert res_env.ok
            assert res_env.output == "allowed=yes-allowed;secret=False"

            # PermissionEngine MUST always prompt for MCP tools, even in trusted mode
            trusted_engine = PermissionEngine(mode="trusted")
            for t in (by_name["demo__echo"], by_name["demo__read_note"]):
                decision = trusted_engine.decide(t, {})
                assert isinstance(decision, NeedsAsk)
                assert "a" not in decision.options
                rec = trusted_engine.record("a", t)
                assert rec.remember is False
                assert t.name not in trusted_engine.grants
        finally:
            client.close()


def test_mcp_network_flag_overrides_readonly_and_tools_allow(tmp_path: Path) -> None:
    cfg = McpServerConfig(
        name="net",
        command=sys.executable,
        args=(str(FIXTURE_SERVER),),
        network=True,
        readonly_tools=("read_note",),
        tools_allow=("read_note",),
    )

    with McpEventLoop() as loop:
        client = McpStdioClient(cfg, loop, session_factory=_fixture_session_factory)
        client.connect()
        try:
            tools = client.to_butter_tools()
            assert [t.name for t in tools] == ["net__read_note"]
            # network=true forces Risk.NETWORK even if listed in readonly_tools
            assert tools[0].risk == Risk.NETWORK
        finally:
            client.close()
