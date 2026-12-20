"""Butter MCP client package (stdio transport, optional `mcp` extra)."""

from butter.mcp.client import (
    BUILTIN_TOOL_NAMES,
    McpRemoteToolInfo,
    McpSdkMissingError,
    McpStdioClient,
    McpToolAdapter,
)
from butter.mcp.config import (
    McpConfigError,
    McpServerConfig,
    build_server_env,
    load_mcp_config,
)
from butter.mcp.loop import McpEventLoop
from butter.mcp.manager import (
    McpManager,
    McpServerStatus,
    load_mcp_selection,
    save_mcp_selection,
)

__all__ = [
    "BUILTIN_TOOL_NAMES",
    "McpConfigError",
    "McpEventLoop",
    "McpManager",
    "McpRemoteToolInfo",
    "McpSdkMissingError",
    "McpServerConfig",
    "McpServerStatus",
    "McpStdioClient",
    "McpToolAdapter",
    "build_server_env",
    "load_mcp_config",
    "load_mcp_selection",
    "save_mcp_selection",
]
