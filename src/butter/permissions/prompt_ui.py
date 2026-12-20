"""Interactive terminal permission prompt UI (Part 2 Section 7.2 & Session 2.2).

Renders a Rich panel (with a clean plain-box fallback if Rich is unavailable)
showing the tool name, risk class, action preview, reason/warning, and allowed
choices ([y] allow once, [n] deny, [a] always allow if permitted, [x] deny & stop).
"""

from __future__ import annotations

import importlib
import os
import sys
from collections.abc import Callable
from typing import Any, TextIO

from butter.core import Risk
from butter.permissions.engine import NeedsAsk, PromptChoice

RISK_COLORS: dict[Risk, str] = {
    Risk.READ: "green",
    Risk.WRITE: "yellow",
    Risk.EXEC: "red",
    Risk.NETWORK: "blue",
    Risk.MCP: "magenta",
}


def format_choices_line(options: tuple[str, ...], domain: str | None = None) -> str:
    """Format the interactive choices prompt line based on allowed options.

    For a fetch_url domain grant the label names the exact host and port, so it
    can never read as a blanket network grant.
    """
    parts = ["[y] allow once", "[n] deny"]
    if "a" in options:
        if domain:
            parts.append(f"[a] always allow fetch from {domain} for this session")
        else:
            parts.append("[a] always allow")
    parts.append("[x] deny and stop")
    return "  ".join(parts)


def format_plain_panel(ask: NeedsAsk, reason: str = "") -> str:
    """Render a plain-text bordered permission prompt panel."""
    reason_line = ask.warning or reason or f"Confirmation required for {ask.risk.value} tool."
    lines = [
        f"+--- Permission Required ({ask.risk.value.upper()}) ---+",
        f"| Tool:    {ask.tool_name}",
        f"| Risk:    {ask.risk.value}",
        f"| Preview: {ask.preview}",
        f"| Reason:  {reason_line}",
        f"| Choices: {format_choices_line(ask.options, ask.domain)}",
        "+------------------------------------------+",
    ]
    return "\n".join(lines)


def _is_plain_mode(plain: bool = False) -> bool:
    """Return True when plain-text output is requested via flag or env."""
    return plain or bool(os.environ.get("NO_COLOR")) or bool(os.environ.get("BUTTER_PLAIN"))


def render_permission_panel(
    ask: NeedsAsk,
    output: TextIO | None = None,
    reason: str = "",
    plain: bool = False,
) -> None:
    """Render the permission prompt panel to output using Rich if available."""
    out = output if output is not None else sys.stdout
    reason_text = ask.warning or reason or f"Confirmation required for {ask.risk.value} tool."
    if _is_plain_mode(plain=plain):
        out.write("\n" + format_plain_panel(ask, reason=reason_text) + "\n")
        out.flush()
        return
    choices_text = format_choices_line(ask.options, ask.domain)

    try:
        rich_console: Any = importlib.import_module("rich.console")
        rich_panel: Any = importlib.import_module("rich.panel")
        rich_markup: Any = importlib.import_module("rich.markup")
        Console = rich_console.Console
        Panel = rich_panel.Panel
        escape = rich_markup.escape

        color = RISK_COLORS.get(ask.risk, "yellow")
        body = (
            f"[bold]Tool:[/bold] {escape(ask.tool_name)}\n"
            f"[bold]Risk:[/bold] [{color}]{ask.risk.value}[/{color}]\n"
            f"[bold]Preview:[/bold] {escape(ask.preview)}\n"
            f"[bold]Reason:[/bold] {escape(reason_text)}\n\n"
            f"{escape(choices_text)}"
        )
        console = Console(file=out, highlight=False)
        console.print(
            Panel(
                body,
                title=f"Permission Required ({ask.risk.value.upper()})",
                border_style=color,
            )
        )
    except ImportError:
        out.write("\n" + format_plain_panel(ask, reason=reason_text) + "\n")
        out.flush()


def prompt_user_permission(
    ask: NeedsAsk,
    input_fn: Callable[[str], str] = input,
    output: TextIO | None = None,
    reason: str = "",
    plain: bool = False,
) -> PromptChoice:
    """Display permission prompt and read a validated user choice."""
    out = output if output is not None else sys.stdout
    render_permission_panel(ask, output=out, reason=reason, plain=plain)

    allowed_choices: set[str] = {"y", "n", "x"}
    if "a" in ask.options:
        allowed_choices.add("a")

    prompt_label = "Allow? [y/n/a/x]: " if "a" in allowed_choices else "Allow? [y/n/x]: "

    while True:
        try:
            raw = input_fn(prompt_label)
        except KeyboardInterrupt:
            return "x"
        except EOFError:
            return "n"

        choice = raw.strip().lower()
        if choice in allowed_choices:
            return choice  # type: ignore[return-value]

        if choice == "a" and "a" not in allowed_choices:
            out.write("'[a] always allow' is disabled for this sensitive action.\n")
        else:
            valid_list = "/".join(sorted(allowed_choices))
            out.write(f"Invalid choice '{choice}'. Enter one of [{valid_list}].\n")
        out.flush()
