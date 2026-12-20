"""MCP server lifecycle manager with failure isolation and /mcp restart (Session 5.13)."""

from __future__ import annotations

import json
import threading
from collections.abc import Callable, Iterable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

from butter.mcp.client import McpStdioClient
from butter.mcp.config import McpConfigError, McpServerConfig, load_mcp_config
from butter.mcp.loop import McpEventLoop
from butter.tools.registry import ToolRegistry

McpStatusKind = Literal["connected", "failed", "disabled", "offline_disabled"]


@dataclass
class McpServerStatus:
    """Observed connection state for one configured MCP server."""

    name: str
    enabled: bool
    network: bool
    status: McpStatusKind
    tool_names: tuple[str, ...] = ()
    error: str | None = None


MCP_SELECTION_FILENAME = "mcp_selection.json"


def load_mcp_selection(workspace_root: Path) -> set[str] | None:
    """Load persisted MCP tool selection from `<workspace>/.butter/mcp_selection.json`."""
    path = Path(workspace_root).resolve() / ".butter" / MCP_SELECTION_FILENAME
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    if not isinstance(data, dict):
        return None
    selected = data.get("selected")
    if selected is None:
        return None
    if not isinstance(selected, list) or not all(isinstance(x, str) for x in selected):
        return None
    return set(selected)


def save_mcp_selection(workspace_root: Path, selected: Iterable[str] | None) -> Path:
    """Persist MCP tool selection to `<workspace>/.butter/mcp_selection.json`."""
    butter_dir = Path(workspace_root).resolve() / ".butter"
    butter_dir.mkdir(parents=True, exist_ok=True)
    path = butter_dir / MCP_SELECTION_FILENAME
    payload = {"selected": sorted(set(selected)) if selected is not None else None}
    path.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    return path


class McpManager:
    """Connects configured MCP servers with per-server failure isolation."""

    def __init__(
        self,
        workspace_root: Path,
        offline: bool = False,
        no_web: bool = False,
        session_factory: Callable[[McpServerConfig, dict[str, str]], Any] | None = None,
        global_path: Path | None = None,
    ) -> None:
        self.workspace_root = Path(workspace_root).resolve()
        self.offline = offline
        self.no_web = no_web
        self._session_factory = session_factory
        self._global_path = global_path
        self._loop = McpEventLoop()
        self._reg_lock = threading.Lock()
        self._configs: dict[str, McpServerConfig] = {}
        self._clients: dict[str, McpStdioClient] = {}
        self._statuses: dict[str, McpServerStatus] = {}
        self.config_error: str | None = None

    @property
    def statuses(self) -> dict[str, McpServerStatus]:
        """Return a shallow copy of per-server statuses."""
        return dict(self._statuses)

    def _connect_one(
        self, cfg: McpServerConfig, registry: ToolRegistry
    ) -> McpServerStatus:
        if not cfg.enabled:
            status = McpServerStatus(
                name=cfg.name,
                enabled=False,
                network=cfg.network,
                status="disabled",
            )
            with self._reg_lock:
                self._statuses[cfg.name] = status
            return status

        if (self.offline or self.no_web) and cfg.network:
            flag = "--offline" if self.offline else "--no-web"
            status = McpServerStatus(
                name=cfg.name,
                enabled=True,
                network=True,
                status="offline_disabled",
                error=f"Disabled in {flag} mode (network=true).",
            )
            with self._reg_lock:
                self._statuses[cfg.name] = status
            return status

        client = McpStdioClient(
            cfg, self._loop, session_factory=self._session_factory
        )
        registered: list[str] = []
        try:
            client.connect()
            tools = client.to_butter_tools()
            with self._reg_lock:
                for tool in tools:
                    registry.register(tool)
                    registered.append(tool.name)
                self._clients[cfg.name] = client
                status = McpServerStatus(
                    name=cfg.name,
                    enabled=True,
                    network=cfg.network,
                    status="connected",
                    tool_names=tuple(registered),
                )
                self._statuses[cfg.name] = status
            return status
        except Exception as exc:
            with self._reg_lock:
                for t_name in registered:
                    registry.unregister(t_name)
            try:
                client.close()
            except Exception:
                pass
            status = McpServerStatus(
                name=cfg.name,
                enabled=True,
                network=cfg.network,
                status="failed",
                error=f"{type(exc).__name__}: {exc}",
            )
            with self._reg_lock:
                self._statuses[cfg.name] = status
            return status

    def start_all(self, registry: ToolRegistry) -> list[McpServerStatus]:
        """Load config, restore persisted selection, and connect servers in parallel."""
        self.config_error = None
        persisted = load_mcp_selection(self.workspace_root)
        if persisted is not None:
            registry.set_mcp_selection(persisted)

        try:
            self._configs = load_mcp_config(
                self.workspace_root, global_path=self._global_path
            )
        except McpConfigError as exc:
            self._configs = {}
            self.config_error = str(exc)
            return []

        if not self._configs:
            return []

        self._loop.start()
        configs_list = list(self._configs.values())
        if len(configs_list) == 1:
            return [self._connect_one(configs_list[0], registry)]

        with ThreadPoolExecutor(max_workers=min(8, len(configs_list))) as pool:
            results = list(pool.map(lambda cfg: self._connect_one(cfg, registry), configs_list))
        return results

    def restart(self, target: str, registry: ToolRegistry) -> list[McpServerStatus]:
        """Restart one named server or all configured servers."""
        name = target.strip()
        if not name or name.lower() == "all":
            self.close()
            return self.start_all(registry)

        prev_status = self._statuses.get(name)
        if prev_status is not None:
            for t_name in prev_status.tool_names:
                registry.unregister(t_name)
        prev_client = self._clients.pop(name, None)
        if prev_client is not None:
            try:
                prev_client.close()
            except Exception:
                pass

        # Reload config so edits to mcp.toml take effect on /mcp restart
        try:
            self._configs = load_mcp_config(
                self.workspace_root, global_path=self._global_path
            )
            self.config_error = None
        except McpConfigError as exc:
            self.config_error = str(exc)
            return [
                McpServerStatus(
                    name=name,
                    enabled=True,
                    network=False,
                    status="failed",
                    error=str(exc),
                )
            ]

        cfg = self._configs.get(name)
        if cfg is None:
            raise KeyError(f"Unknown MCP server '{name}'.")
        return [self._connect_one(cfg, registry)]

    def format_status(self) -> str:
        """Render a human-readable status summary for `/mcp`."""
        if self.config_error:
            return f"MCP config error: {self.config_error}"
        if not self._statuses:
            return "No MCP servers configured."
        lines = ["MCP servers:"]
        for st in self._statuses.values():
            if st.status == "connected":
                tools_str = ", ".join(st.tool_names) if st.tool_names else "none"
                lines.append(
                    f"  {st.name}: connected ({len(st.tool_names)} tool(s): {tools_str})"
                )
            elif st.status == "failed":
                lines.append(f"  {st.name}: failed ({st.error})")
            elif st.status == "offline_disabled":
                lines.append(f"  {st.name}: disabled ({st.error})")
            else:
                lines.append(f"  {st.name}: disabled")
        return "\n".join(lines)

    def close(self) -> None:
        """Disconnect all active MCP clients and stop the background event loop."""
        for client in list(self._clients.values()):
            try:
                client.close()
            except Exception:
                pass
        self._clients.clear()
        self._loop.stop()
