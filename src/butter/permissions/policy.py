"""Permission policy defining allow/deny rules by Risk level and tool."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from butter.core import Decision, Risk

if TYPE_CHECKING:
    from butter.tools.base import Tool


class PermissionPolicy:
    """Policy governing tool execution permissions.

    In Session 1.3, implements auto-allow for READ risk tools and
    explicit-deny default for all other Risk classes.
    """

    def __init__(self, allowed_risks: set[Risk] | None = None) -> None:
        self.allowed_risks: set[Risk] = (
            allowed_risks if allowed_risks is not None else {Risk.READ}
        )

    def decide(self, tool: Tool, args: dict[str, Any]) -> Decision:
        """Evaluate permission for a tool execution request.

        Args:
            tool: Tool requested to execute.
            args: Validated arguments for the tool.

        Returns:
            Decision carrying allowed flag and descriptive reason.
        """
        if tool.risk in self.allowed_risks:
            return Decision(
                allowed=True,
                reason=f"Auto-allowed: tool risk '{tool.risk.value}' is permitted by policy",
            )
        return Decision(
            allowed=False,
            reason=(
                f"Denied: tool '{tool.name}' requires {tool.risk.value} permission "
                "(interactive prompting not yet enabled)"
            ),
        )
