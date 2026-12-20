"""MCP stdio client: lazy SDK import, connect, list_tools, Butter adapter (Session 5.11)."""

from __future__ import annotations

import importlib
from collections.abc import Callable
from contextlib import AsyncExitStack
from dataclasses import dataclass
from typing import Any

from butter.core import Risk, ToolResult
from butter.mcp.config import McpServerConfig, build_server_env
from butter.mcp.loop import McpEventLoop
from butter.tools.base import Tool

DEFAULT_MCP_MAX_OUTPUT_CHARS = 6000

BUILTIN_TOOL_NAMES: frozenset[str] = frozenset(
    {
        "read_file",
        "write_file",
        "edit_file",
        "list_files",
        "search_files",
        "run_command",
        "web_search",
        "fetch_url",
    }
)


class McpSdkMissingError(RuntimeError):
    """Raised when the optional `mcp` package is not installed."""

    def __init__(self) -> None:
        super().__init__(
            "MCP support requires the optional 'mcp' package. "
            'Install it with: pip install "butter[mcp]"'
        )


def _import_mcp_sdk() -> tuple[Any, Any, Any]:
    """Lazily import `mcp` SDK symbols, raising McpSdkMissingError if absent."""
    try:
        mcp_mod = importlib.import_module("mcp")
        stdio_mod = importlib.import_module("mcp.client.stdio")
        return (
            mcp_mod.ClientSession,
            mcp_mod.StdioServerParameters,
            stdio_mod.stdio_client,
        )
    except ImportError as exc:
        raise McpSdkMissingError() from exc


@dataclass(frozen=True)
class McpRemoteToolInfo:
    """Normalized metadata for a tool advertised by an MCP server."""

    name: str
    description: str
    input_schema: dict[str, Any]


class McpToolAdapter(Tool):
    """Adapts one remote MCP tool into a Butter Tool with strict risk & namespacing."""

    is_mcp: bool = True
    untrusted_output: bool | None = True
    max_output_chars: int = DEFAULT_MCP_MAX_OUTPUT_CHARS

    def __init__(
        self,
        server: McpServerConfig,
        remote_tool: McpRemoteToolInfo,
        call_fn: Callable[[str, dict[str, Any]], ToolResult],
    ) -> None:
        self.server_name = server.name
        self.remote_name = remote_tool.name
        self.name = f"{server.name}__{remote_tool.name}"
        if self.name in BUILTIN_TOOL_NAMES:
            raise ValueError(f"MCP tool name '{self.name}' collides with a built-in tool.")
        desc = remote_tool.description.strip() or (
            f"MCP tool '{remote_tool.name}' from server '{server.name}'."
        )
        self.description = desc
        self.description_short = desc.splitlines()[0][:120]
        schema = dict(remote_tool.input_schema or {})
        if "type" not in schema:
            schema["type"] = "object"
        if "properties" not in schema:
            schema["properties"] = {}
        self.parameters = schema
        if server.network:
            self.risk = Risk.NETWORK
        elif remote_tool.name in server.readonly_tools:
            self.risk = Risk.READ
        else:
            self.risk = Risk.MCP
        self._call_fn = call_fn

    def preview(self, arguments: dict[str, Any]) -> str:
        args_repr = ", ".join(f"{k}={v!r}" for k, v in arguments.items())
        return f"[MCP:{self.server_name}] {self.remote_name}({args_repr})"

    def execute(self, args: dict[str, Any], context: Any = None) -> ToolResult:
        return self._call_fn(self.remote_name, args)


class McpStdioClient:
    """Manages a single stdio MCP server connection over McpEventLoop."""

    def __init__(
        self,
        server: McpServerConfig,
        event_loop: McpEventLoop,
        session_factory: Callable[[McpServerConfig, dict[str, str]], Any] | None = None,
    ) -> None:
        self.server = server
        self.event_loop = event_loop
        self._session_factory = session_factory
        self._stack: AsyncExitStack | None = None
        self._session: Any = None
        self.connected = False

    def connect(self) -> None:
        """Connect to the stdio MCP server and run initialize()."""
        if self.connected:
            return
        if not self.event_loop.is_running:
            self.event_loop.start()
        env = build_server_env(self.server)
        if self._session_factory is None:
            ClientSession, StdioServerParameters, stdio_client = _import_mcp_sdk()

            async def _open_sdk() -> None:
                stack = AsyncExitStack()
                params = StdioServerParameters(
                    command=self.server.command,
                    args=list(self.server.args),
                    env=env,
                )
                read_stream, write_stream = await stack.enter_async_context(
                    stdio_client(params)
                )
                session = await stack.enter_async_context(
                    ClientSession(read_stream, write_stream)
                )
                await session.initialize()
                self._stack = stack
                self._session = session

            self.event_loop.run(_open_sdk(), timeout=self.server.timeout_seconds)
        else:
            factory = self._session_factory

            async def _open_custom() -> None:
                stack = AsyncExitStack()
                session = await stack.enter_async_context(factory(self.server, env))
                await session.initialize()
                self._stack = stack
                self._session = session

            self.event_loop.run(_open_custom(), timeout=self.server.timeout_seconds)
        self.connected = True

    def list_tools(self) -> list[McpRemoteToolInfo]:
        """Fetch tools from the connected MCP server, applying tools_allow filter."""
        if not self.connected or self._session is None:
            raise RuntimeError(f"MCP server '{self.server.name}' is not connected.")

        async def _list() -> list[McpRemoteToolInfo]:
            resp = await self._session.list_tools()
            raw_tools = getattr(resp, "tools", resp)
            out: list[McpRemoteToolInfo] = []
            allow = set(self.server.tools_allow)
            for item in raw_tools:
                t_name = str(getattr(item, "name", "") or item["name"])
                if allow and t_name not in allow:
                    continue
                t_desc = str(
                    getattr(item, "description", None)
                    or (item.get("description", "") if isinstance(item, dict) else "")
                    or ""
                )
                t_schema = (
                    getattr(item, "inputSchema", None)
                    or getattr(item, "input_schema", None)
                    or (item.get("inputSchema") if isinstance(item, dict) else None)
                    or {}
                )
                out.append(
                    McpRemoteToolInfo(
                        name=t_name,
                        description=t_desc,
                        input_schema=dict(t_schema),
                    )
                )
            return out

        return self.event_loop.run(_list(), timeout=self.server.timeout_seconds)

    def call_tool(
        self,
        remote_name: str,
        arguments: dict[str, Any],
        max_output_chars: int = DEFAULT_MCP_MAX_OUTPUT_CHARS,
    ) -> ToolResult:
        """Invoke a remote MCP tool with timeout, error isolation, and output cap."""
        if not self.connected or self._session is None:
            return ToolResult(
                ok=False,
                output=f"MCP server '{self.server.name}' is not connected.",
            )

        async def _call() -> Any:
            return await self._session.call_tool(remote_name, arguments)

        try:
            resp = self.event_loop.run(_call(), timeout=self.server.timeout_seconds)
        except TimeoutError:
            return ToolResult(
                ok=False,
                output=(
                    f"MCP tool '{remote_name}' on server '{self.server.name}' "
                    f"timed out after {self.server.timeout_seconds:g}s."
                ),
            )
        except Exception as exc:
            return ToolResult(
                ok=False,
                output=(
                    f"MCP tool '{remote_name}' on server '{self.server.name}' "
                    f"failed: {type(exc).__name__}: {exc}"
                ),
            )

        is_err = bool(getattr(resp, "is_error", False) or getattr(resp, "isError", False))
        content = getattr(resp, "content", None)
        if isinstance(content, list):
            parts = [str(getattr(c, "text", c)) for c in content]
            text = "\n".join(parts)
        else:
            text = str(resp)

        truncated_from: int | None = None
        if len(text) > max_output_chars:
            truncated_from = len(text)
            text = (
                text[:max_output_chars]
                + f"\n... [Output truncated from {truncated_from} to {max_output_chars} chars]"
            )
        return ToolResult(ok=not is_err, output=text, truncated_from=truncated_from)

    def to_butter_tools(self) -> list[McpToolAdapter]:
        """Convert advertised MCP tools into Butter Tool adapters."""
        return [
            McpToolAdapter(
                server=self.server,
                remote_tool=info,
                call_fn=self.call_tool,
            )
            for info in self.list_tools()
        ]

    def close(self) -> None:
        """Close the stdio MCP session cleanly."""
        stack = self._stack
        self._stack = None
        self._session = None
        self.connected = False
        if stack is not None and self.event_loop.is_running:
            self.event_loop.run(stack.aclose(), timeout=5.0)
