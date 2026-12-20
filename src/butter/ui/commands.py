"""Slash command registry and help formatting (Session 5.9)."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

CommandHandler = Callable[[str], bool | None]


@dataclass(frozen=True)
class SlashCommandSpec:
    """Metadata and handler for a single slash command."""

    name: str
    usage: str
    description: str
    handler: CommandHandler


class SlashCommandRegistry:
    """Registry mapping slash command names to handlers and help metadata."""

    def __init__(self) -> None:
        self._commands: dict[str, SlashCommandSpec] = {}

    def register(
        self,
        name: str,
        usage: str,
        description: str,
        handler: CommandHandler,
    ) -> None:
        """Register a slash command (normalized to lowercase with leading '/')."""
        key = name.strip().lower()
        if not key.startswith("/"):
            key = f"/{key}"
        self._commands[key] = SlashCommandSpec(
            name=key,
            usage=usage,
            description=description,
            handler=handler,
        )

    def names(self) -> tuple[str, ...]:
        """Return registered command names in registration order."""
        return tuple(self._commands.keys())

    def specs(self) -> tuple[SlashCommandSpec, ...]:
        """Return all registered command specs in registration order."""
        return tuple(self._commands.values())

    def dispatch(self, raw_input: str) -> tuple[bool, bool]:
        """Dispatch a raw user line if it matches a registered command.

        Returns (handled, should_exit).
        """
        stripped = raw_input.strip()
        if not stripped.startswith("/"):
            return False, False
        head, _, rest = stripped.partition(" ")
        spec = self._commands.get(head.lower())
        if spec is None:
            return False, False
        result = spec.handler(rest.strip())
        return True, (result is False)

    def format_help(self) -> str:
        """Return a formatted help listing for all registered commands."""
        if not self._commands:
            return "No slash commands registered."
        width = max(len(spec.usage) for spec in self._commands.values()) + 2
        lines = ["Available commands:"]
        for spec in self._commands.values():
            lines.append(f"  {spec.usage:<{width}} {spec.description}")
        return "\n".join(lines)
