"""MCP server configuration parsing (Session 5.10)."""

from __future__ import annotations

import os
import re
import tomllib
from dataclasses import dataclass
from pathlib import Path
from typing import Any

_VALID_SERVER_NAME = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9_-]*$")


class McpConfigError(ValueError):
    """Raised when an MCP configuration file is malformed or invalid."""


@dataclass(frozen=True)
class McpServerConfig:
    """Configuration for a single stdio MCP server."""

    name: str
    command: str
    args: tuple[str, ...] = ()
    env_allowlist: tuple[str, ...] = ()
    env_literal: tuple[tuple[str, str], ...] = ()
    enabled: bool = True
    network: bool = False
    readonly_tools: tuple[str, ...] = ()
    tools_allow: tuple[str, ...] = ()
    timeout_seconds: float = 30.0


def build_server_env(
    server: McpServerConfig,
    environ: dict[str, str] | None = None,
) -> dict[str, str]:
    """Build a minimal subprocess env containing ONLY variables named in config."""
    source = os.environ if environ is None else environ
    out: dict[str, str] = {}
    for var_name in server.env_allowlist:
        if var_name in source:
            out[var_name] = source[var_name]
    for key, val in server.env_literal:
        out[key] = val
    return out


def _as_str_tuple(raw: Any, field: str, server_name: str) -> tuple[str, ...]:
    if raw is None:
        return ()
    if not isinstance(raw, list) or not all(isinstance(x, str) for x in raw):
        raise McpConfigError(
            f"MCP server '{server_name}' field '{field}' must be a list of strings."
        )
    return tuple(raw)


def _parse_env(
    raw: Any, server_name: str
) -> tuple[tuple[str, ...], tuple[tuple[str, str], ...]]:
    if raw is None:
        return (), ()
    if isinstance(raw, list) and all(isinstance(x, str) for x in raw):
        return tuple(raw), ()
    if isinstance(raw, dict) and all(
        isinstance(k, str) and isinstance(v, str) for k, v in raw.items()
    ):
        return (), tuple(raw.items())
    raise McpConfigError(
        f"MCP server '{server_name}' field 'env' must be a list of var names or string table."
    )


def _parse_server(name: str, data: Any) -> McpServerConfig:
    if not _VALID_SERVER_NAME.match(name) or "__" in name:
        raise McpConfigError(
            f"Invalid MCP server name '{name}': use letters, digits, '-' or '_' (no '__')."
        )
    if not isinstance(data, dict):
        raise McpConfigError(f"MCP server '{name}' must be a TOML table.")

    command = data.get("command")
    if not isinstance(command, str) or not command.strip():
        raise McpConfigError(f"MCP server '{name}' requires a non-empty 'command' string.")

    args = _as_str_tuple(data.get("args"), "args", name)
    env_allowlist, env_literal = _parse_env(data.get("env"), name)
    readonly_tools = _as_str_tuple(data.get("readonly_tools"), "readonly_tools", name)
    tools_allow = _as_str_tuple(data.get("tools_allow"), "tools_allow", name)

    enabled = data.get("enabled", True)
    if not isinstance(enabled, bool):
        raise McpConfigError(f"MCP server '{name}' field 'enabled' must be a boolean.")

    network = data.get("network", False)
    if not isinstance(network, bool):
        raise McpConfigError(f"MCP server '{name}' field 'network' must be a boolean.")

    timeout_raw = data.get("timeout_seconds", 30.0)
    if (
        isinstance(timeout_raw, bool)
        or not isinstance(timeout_raw, (int, float))
        or timeout_raw <= 0
    ):
        raise McpConfigError(
            f"MCP server '{name}' field 'timeout_seconds' must be a positive number."
        )

    return McpServerConfig(
        name=name,
        command=command.strip(),
        args=args,
        env_allowlist=env_allowlist,
        env_literal=env_literal,
        enabled=enabled,
        network=network,
        readonly_tools=readonly_tools,
        tools_allow=tools_allow,
        timeout_seconds=float(timeout_raw),
    )


def _load_one_file(path: Path) -> dict[str, McpServerConfig]:
    if not path.is_file():
        return {}
    try:
        raw_text = path.read_text(encoding="utf-8")
        data = tomllib.loads(raw_text)
    except (OSError, tomllib.TOMLDecodeError) as exc:
        raise McpConfigError(f"Invalid MCP config in {path.as_posix()}: {exc}") from exc

    servers_raw = data.get("servers", data)
    if not isinstance(servers_raw, dict):
        raise McpConfigError(f"Invalid [servers] section in {path.as_posix()}.")

    out: dict[str, McpServerConfig] = {}
    for name, entry in servers_raw.items():
        if name == "servers":
            continue
        out[name] = _parse_server(name, entry)
    return out


def load_mcp_config(
    workspace_root: Path,
    global_path: Path | None = None,
) -> dict[str, McpServerConfig]:
    """Load and merge global (~/.butter/mcp.toml) and project (.butter/mcp.toml) configs."""
    resolved_global = (
        global_path if global_path is not None else Path.home() / ".butter" / "mcp.toml"
    )
    project_path = workspace_root / ".butter" / "mcp.toml"
    merged = _load_one_file(resolved_global)
    merged.update(_load_one_file(project_path))
    return merged
