"""Tool registry for registering, looking up, and filtering tools."""

from __future__ import annotations

from collections.abc import Iterable, Iterator
from typing import Any

from butter.core import Risk
from butter.tools.base import Tool

MAX_TOTAL_TOOLS = 16
MAX_BUILTIN_TOOLS = 10
MAX_MCP_TOOLS = 6


class _PlanRecallMemoryTool:
    """Plan-mode read-only view of the `memory` tool exposing only `recall`."""

    risk = Risk.READ
    is_mcp = False
    path_parameters: tuple[str, ...] = ()

    def __init__(self, inner: Tool) -> None:
        self._inner = inner
        self.name = inner.name
        self.description = "Recall durable project facts (read-only in plan mode)."
        self.description_short = "Recall durable project facts."
        self.max_output_chars = inner.max_output_chars
        self.parameters = {
            "type": "object",
            "properties": {
                "operation": {
                    "type": "string",
                    "enum": ["recall"],
                    "description": "Read-only recall operation.",
                },
                "query": {
                    "type": "string",
                    "description": "Search query for recall.",
                },
            },
            "required": ["operation", "query"],
        }

    def preview(self, args: dict[str, Any]) -> str:
        preview_fn = getattr(self._inner, "preview", None)
        if callable(preview_fn):
            return str(preview_fn(args))
        return f"{self.name}({args})"

    def execute(self, args: dict[str, Any], context: Any = None) -> Any:
        raise NotImplementedError("Plan-mode view is schema-only; execute via ToolExecutor.")

    def to_openai_schema(self, short: bool = False) -> dict[str, Any]:
        desc = self.description_short if short else self.description
        return {
            "type": "function",
            "function": {
                "name": self.name,
                "description": desc,
                "parameters": self.parameters,
            },
        }


class DuplicateToolError(ValueError):
    """Raised when attempting to register a tool with an already-registered name."""


class ToolNotFoundError(KeyError):
    """Raised when looking up an unregistered tool name."""


class ToolRegistry:
    """Registry maintaining all available tools for Butter agent sessions."""

    def __init__(self) -> None:
        self._tools: dict[str, Tool] = {}
        self._enabled_mcp_tools: set[str] | None = None

    def set_mcp_selection(self, names: Iterable[str] | None) -> None:
        """Restrict exposed MCP tools to `names` (or None for automatic cap)."""
        self._enabled_mcp_tools = set(names) if names is not None else None

    def mcp_selection(self) -> set[str] | None:
        """Return the active MCP tool allow-selection, or None if automatic."""
        return set(self._enabled_mcp_tools) if self._enabled_mcp_tools is not None else None

    def register(self, tool: Tool) -> None:
        """Register a new tool.

        Args:
            tool: Tool instance to register.

        Raises:
            TypeError: If tool is not an instance of Tool.
            DuplicateToolError: If tool.name is already registered.
        """
        if not isinstance(tool, Tool):
            raise TypeError(f"Expected Tool instance, got {type(tool).__name__}")

        if tool.name in self._tools:
            raise DuplicateToolError(
                f"Cannot register duplicate tool '{tool.name}'. "
                "Tool names must be globally unique."
            )

        self._tools[tool.name] = tool

    def get(self, name: str) -> Tool | None:
        """Look up tool by name; returns None if not registered."""
        return self._tools.get(name)

    def get_tool(self, name: str) -> Tool:
        """Look up tool by name; raises ToolNotFoundError if not registered."""
        tool = self._tools.get(name)
        if tool is None:
            raise ToolNotFoundError(
                f"Tool '{name}' is not registered. Available: {self.list_names()}"
            )
        return tool

    def unregister(self, name: str) -> Tool | None:
        """Remove a tool from the registry if present."""
        return self._tools.pop(name, None)

    def list_tools(self) -> list[Tool]:
        """Return a list of all registered tools."""
        return list(self._tools.values())

    def list_names(self) -> list[str]:
        """Return a sorted list of registered tool names."""
        return sorted(self._tools.keys())

    def for_model(
        self,
        mode: str = "ask",
        offline: bool = True,
        enforce_budget: bool = True,
    ) -> list[Tool]:
        """Return subset of tools suitable for model exposure under current mode.

        Per Part 3 Section 8.2 and Part 7/8 tool budget (16 total: 10 built-ins + 6 MCP):
        - In 'plan' mode: only READ risk tools are exposed to the model.
        - In 'offline' mode: NETWORK risk tools are filtered out.
        - MCP tools are ordered deterministically by (risk, server_name, tool_name).
        - By default (when no explicit selection is set), only read-only MCP tools
          (Risk.READ) are active; /tools select can enable any allowed MCP tools
          up to the 6-slot MCP / 16-total budget.
        """
        builtins: list[Tool] = []
        mcp_candidates: list[Tool] = []
        for tool in self._tools.values():
            if mode == "plan":
                if tool.name == "memory":
                    builtins.append(_PlanRecallMemoryTool(tool))  # type: ignore[arg-type]
                    continue
                if tool.risk != Risk.READ:
                    continue
            if offline and tool.risk == Risk.NETWORK:
                continue
            if getattr(tool, "is_mcp", False):
                mcp_candidates.append(tool)
            else:
                builtins.append(tool)

        risk_rank = {Risk.READ: 0, Risk.MCP: 1, Risk.NETWORK: 2}
        mcp_candidates.sort(
            key=lambda t: (
                risk_rank.get(t.risk, 9),
                str(getattr(t, "server_name", "")),
                str(getattr(t, "remote_name", t.name)),
            )
        )

        if not enforce_budget:
            if self._enabled_mcp_tools is not None:
                mcp_candidates = [t for t in mcp_candidates if t.name in self._enabled_mcp_tools]
            return builtins + mcp_candidates

        kept_builtins = builtins[:MAX_TOTAL_TOOLS]
        mcp_slots = min(MAX_MCP_TOOLS, max(0, MAX_TOTAL_TOOLS - len(kept_builtins)))
        if self._enabled_mcp_tools is not None:
            mcp_candidates = [t for t in mcp_candidates if t.name in self._enabled_mcp_tools]
        else:
            mcp_candidates = [t for t in mcp_candidates if t.risk == Risk.READ]
        kept_mcp = mcp_candidates[:mcp_slots]
        return kept_builtins + kept_mcp

    def list_mcp_tools(
        self, mode: str = "ask", offline: bool = True
    ) -> list[Tool]:
        """Return all allowed MCP tools in fixed deterministic order (independent of selection)."""
        risk_rank = {Risk.READ: 0, Risk.MCP: 1, Risk.NETWORK: 2}
        return sorted(
            (
                t
                for t in self._tools.values()
                if getattr(t, "is_mcp", False)
                and not (mode == "plan" and t.risk != Risk.READ)
                and not (offline and t.risk == Risk.NETWORK)
            ),
            key=lambda t: (
                risk_rank.get(t.risk, 9),
                str(getattr(t, "server_name", "")),
                str(getattr(t, "remote_name", t.name)),
            ),
        )

    def mcp_budget_report(
        self, mode: str = "ask", offline: bool = True
    ) -> tuple[list[Tool], list[Tool], int]:
        """Return (active_mcp, excluded_mcp, available_mcp_slots) under current mode."""
        all_allowed = self.for_model(mode=mode, offline=offline, enforce_budget=False)
        builtins_count = sum(1 for t in all_allowed if not getattr(t, "is_mcp", False))
        mcp_slots = min(MAX_MCP_TOOLS, max(0, MAX_TOTAL_TOOLS - builtins_count))
        active = self.for_model(mode=mode, offline=offline, enforce_budget=True)
        active_mcp = [t for t in active if getattr(t, "is_mcp", False)]
        active_names = {t.name for t in active_mcp}
        all_mcp = self.list_mcp_tools(mode=mode, offline=offline)
        excluded_mcp = [t for t in all_mcp if t.name not in active_names]
        return active_mcp, excluded_mcp, mcp_slots

    def __getitem__(self, name: str) -> Tool:
        return self.get_tool(name)

    def __contains__(self, name: str) -> bool:
        return name in self._tools

    def __len__(self) -> int:
        return len(self._tools)

    def __iter__(self) -> Iterator[Tool]:
        return iter(self._tools.values())
