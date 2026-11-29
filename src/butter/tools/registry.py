"""Tool registry for registering, looking up, and filtering tools."""

from __future__ import annotations

from typing import Iterator

from butter.core import Risk
from butter.tools.base import Tool


class DuplicateToolError(ValueError):
    """Raised when attempting to register a tool with an already-registered name."""


class ToolNotFoundError(KeyError):
    """Raised when looking up an unregistered tool name."""


class ToolRegistry:
    """Registry maintaining all available tools for Butter agent sessions."""

    def __init__(self) -> None:
        self._tools: dict[str, Tool] = {}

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

    def for_model(self, mode: str = "ask", offline: bool = True) -> list[Tool]:
        """Return subset of tools suitable for model exposure under current mode.

        Per Part 3 Section 8.2:
        - In 'plan' mode: only READ risk tools are exposed to the model.
        - In 'offline' mode: NETWORK risk tools are filtered out.
        - 'Tools the model cannot call are never shown to it.'

        Args:
            mode: Operating mode ('ask', 'trusted', 'locked', 'plan').
            offline: True if network access is restricted.

        Returns:
            List of allowed tools.
        """
        allowed: list[Tool] = []
        for tool in self._tools.values():
            if mode == "plan" and tool.risk != Risk.READ:
                continue
            if offline and tool.risk == Risk.NETWORK:
                continue
            allowed.append(tool)
        return allowed

    def __getitem__(self, name: str) -> Tool:
        return self.get_tool(name)

    def __contains__(self, name: str) -> bool:
        return name in self._tools

    def __len__(self) -> int:
        return len(self._tools)

    def __iter__(self) -> Iterator[Tool]:
        return iter(self._tools.values())
