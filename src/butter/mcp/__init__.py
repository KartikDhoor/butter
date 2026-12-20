"""Butter MCP client package (stdio transport, optional `mcp` extra)."""

from butter.mcp.config import (
    McpConfigError,
    McpServerConfig,
    build_server_env,
    load_mcp_config,
)
from butter.mcp.loop import McpEventLoop

__all__ = [
    "McpConfigError",
    "McpEventLoop",
    "McpServerConfig",
    "build_server_env",
    "load_mcp_config",
]
