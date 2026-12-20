"""Tests for MCP call_tool path: untrusted wrapper, timeout, and output caps (Session 5.12)."""

from __future__ import annotations

import sys
from pathlib import Path

from butter.core import UNTRUSTED_BEGIN, UNTRUSTED_END, ToolCall
from butter.mcp import McpEventLoop, McpServerConfig, McpStdioClient
from butter.permissions import PermissionEngine
from butter.tools import ToolExecutor, ToolRegistry
from tests.test_mcp_client import FIXTURE_SERVER, _fixture_session_factory


def test_mcp_call_tool_untrusted_wrapper_cap_and_denial(tmp_path: Path) -> None:
    cfg = McpServerConfig(
        name="demo",
        command=sys.executable,
        args=(str(FIXTURE_SERVER),),
        readonly_tools=("echo", "big_output"),
        timeout_seconds=5.0,
    )
    with McpEventLoop() as loop:
        client = McpStdioClient(cfg, loop, session_factory=_fixture_session_factory)
        client.connect()
        try:
            reg = ToolRegistry()
            for tool in client.to_butter_tools():
                reg.register(tool)

            # 1. Denied call does not execute
            deny_exec = ToolExecutor(
                reg, PermissionEngine(mode="trusted"), tmp_path, prompt_fn=lambda _a: "n"
            )
            denied = deny_exec.run(ToolCall(id="1", name="demo__echo", arguments={"text": "hi"}))
            assert not denied.ok
            assert UNTRUSTED_BEGIN not in denied.output

            # 2. Approved echo call is wrapped with untrusted markers and mcp:// source
            allow_exec = ToolExecutor(
                reg, PermissionEngine(mode="trusted"), tmp_path, prompt_fn=lambda _a: "y"
            )
            echo_res = allow_exec.run(
                ToolCall(id="2", name="demo__echo", arguments={"text": "hello"})
            )
            assert echo_res.ok
            assert UNTRUSTED_BEGIN in echo_res.output
            assert UNTRUSTED_END in echo_res.output
            assert "Source: mcp://demo/echo" in echo_res.output
            assert "MCP tool output" in echo_res.output
            assert "echo:hello" in echo_res.output

            # 3. Oversized output with forged markers + chat-template token is capped & sanitized
            big_res = allow_exec.run(ToolCall(id="3", name="demo__big_output", arguments={}))
            assert big_res.ok
            assert big_res.truncated_from is not None and big_res.truncated_from > 6000
            assert big_res.output.startswith("Reminder:")
            assert big_res.output.count(UNTRUSTED_END) == 1
            assert big_res.output.endswith(UNTRUSTED_END)
            assert "<|im_start|>" not in big_res.output

            # 4. Server-side isError=True is returned as ok=False and NOT wrapped
            err_res = client.call_tool("missing_tool", {})
            assert not err_res.ok
            assert UNTRUSTED_BEGIN not in err_res.output
        finally:
            client.close()


def test_mcp_call_tool_timeout_returns_graceful_error(tmp_path: Path) -> None:
    cfg = McpServerConfig(
        name="demo",
        command=sys.executable,
        args=(str(FIXTURE_SERVER),),
        readonly_tools=("slow_tool",),
        timeout_seconds=5.0,
    )
    with McpEventLoop() as loop:
        client = McpStdioClient(cfg, loop, session_factory=_fixture_session_factory)
        client.connect()
        try:
            client.server = McpServerConfig(
                name="demo",
                command=sys.executable,
                args=(str(FIXTURE_SERVER),),
                readonly_tools=("slow_tool",),
                timeout_seconds=0.15,
            )
            reg = ToolRegistry()
            for tool in client.to_butter_tools():
                reg.register(tool)
            executor = ToolExecutor(
                reg, PermissionEngine(mode="ask"), tmp_path, prompt_fn=lambda _a: "y"
            )
            res = executor.run(
                ToolCall(id="t1", name="demo__slow_tool", arguments={"sleep_seconds": 1.0})
            )
            assert not res.ok
            assert "timed out after 0.15s" in res.output
            assert UNTRUSTED_BEGIN not in res.output
        finally:
            client.close()
