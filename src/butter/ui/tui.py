"""Rich terminal renderer subscribing to Butter's EventBus (Session 5.2)."""

from __future__ import annotations

import json
from typing import Any

from rich.console import Console
from rich.panel import Panel
from rich.text import Text

from butter.core import Risk, ToolCall, ToolResult
from butter.session.audit import mask_secrets, mask_value
from butter.ui.diff import render_diff as _render_diff
from butter.ui.diff import render_unified_diff_text as _render_unified_diff_text
from butter.ui.events import (
    ContextNotice,
    Event,
    PermissionNeeded,
    ProviderCallFinished,
    ProviderCallStarted,
    TaskFinished,
    ThinkingDelta,
    ToolFinished,
    ToolRequested,
    format_tool_activity,
)
from butter.ui.spinner import ElapsedSpinner

SIDE_BY_SIDE_MIN_WIDTH = 120
COLLAPSE_MAX_LINES = 15


def collapse_lines(text: str, max_lines: int = COLLAPSE_MAX_LINES) -> tuple[str, int]:
    """Collapse text beyond max_lines, returning (display_text, hidden_count)."""
    lines = text.splitlines()
    if len(lines) <= max_lines:
        return text, 0
    hidden = len(lines) - max_lines
    preview = "\n".join(lines[:max_lines])
    return f"{preview}\n... ({hidden} more lines; type /expand to view)", hidden


def format_status_footer(
    tokens_used: int,
    window_tokens: int,
    mode: str,
    provider_name: str,
    model_name: str,
    suffix: str = "",
) -> str:
    """Format the live status footer line with tokens, mode, and provider."""
    pct = round(100 * tokens_used / window_tokens) if window_tokens > 0 else 0
    line = (
        f"tokens: {tokens_used}/{window_tokens} ({pct}%) | "
        f"mode: {mode} | provider: {provider_name}:{model_name}"
    )
    if suffix:
        line += f" | {suffix}"
    return line


def _console_width(console: Console) -> int:
    """Return explicit Console._width when set, otherwise console.width."""
    explicit = getattr(console, "_width", None)
    return explicit if isinstance(explicit, int) and explicit > 0 else console.width


RISK_STYLES: dict[Risk, tuple[str, str]] = {
    Risk.READ: ("cyan", "READ"),
    Risk.WRITE: ("yellow", "WRITE"),
    Risk.EXEC: ("red", "EXEC"),
    Risk.NETWORK: ("magenta", "NETWORK"),
    Risk.MCP: ("magenta", "MCP"),
}


class RichRenderer:
    """Renders agent events as Rich panels with risk-colored borders."""

    def __init__(
        self,
        console: Console | None = None,
        verbose: bool = False,
        extra_secrets: tuple[str, ...] = (),
        enable_spinner: bool | None = None,
        collapse_max_lines: int = COLLAPSE_MAX_LINES,
    ) -> None:
        self.console = console if console is not None else Console()
        self.verbose = verbose
        self.extra_secrets = extra_secrets
        self.collapse_max_lines = max(1, collapse_max_lines)
        self._thinking_parts: list[str] = []
        self._tool_risks: dict[str, Risk | None] = {}
        self._rendered_any_text = False
        self.last_tool_title: str | None = None
        self.last_tool_output: str | None = None
        self.spinner = ElapsedSpinner(
            self.console,
            enabled=enable_spinner,
        )

    def _flush_thinking(self, title: str = "Assistant", border_style: str = "blue") -> None:
        """Render buffered model text inside a Rich panel and clear the buffer."""
        raw_text = "".join(self._thinking_parts).strip()
        self._thinking_parts.clear()
        if not raw_text:
            return
        safe_text = mask_secrets(raw_text, self.extra_secrets)
        self.console.print(
            Panel(
                Text(safe_text),
                title=title,
                title_align="left",
                border_style=border_style,
            )
        )
        self._rendered_any_text = True

    def on_tool_activity(
        self, call: ToolCall, result: ToolResult, risk: Risk | None = None
    ) -> None:
        """Render one tool call and its result as a risk-colored Rich panel."""
        if self.verbose:
            raw: Any = mask_value(
                {"id": call.id, "name": call.name, "arguments": call.arguments},
                self.extra_secrets,
            )
            self.console.print(
                Text(
                    f"[verbose] raw tool call: {json.dumps(raw, ensure_ascii=False)}",
                    style="dim",
                )
            )

        color, risk_label = RISK_STYLES.get(risk, ("white", "TOOL")) if risk else ("white", "TOOL")
        if not result.ok:
            color = "red"
        body = mask_secrets(format_tool_activity(call, result), self.extra_secrets)
        safe_output = mask_secrets(result.output, self.extra_secrets)
        status = "ok" if result.ok else "failed"
        self.last_tool_title = f"{risk_label} · {call.name} ({status})"
        self.last_tool_output = safe_output
        collapsed, hidden = collapse_lines(safe_output, self.collapse_max_lines)
        if hidden > 0:
            body = f"{body}\n{collapsed}"
        self.console.print(
            Panel(
                Text(body, overflow="fold"),
                title=f"[{color}]{risk_label}[/{color}] · {call.name} ({status})",
                title_align="left",
                border_style=color,
            )
        )

    def expand_last(self) -> bool:
        """Render the full last tool output if available; return True if rendered."""
        if self.last_tool_output is None:
            self.console.print(Text("No tool output to expand.", style="dim"))
            return False
        title = Text(f"{self.last_tool_title or 'Tool'} [expanded]")
        self.console.print(
            Panel(
                Text(self.last_tool_output),
                title=title,
                title_align="left",
                border_style="cyan",
            )
        )
        return True

    def render_footer(
        self,
        tokens_used: int,
        window_tokens: int,
        mode: str,
        provider_name: str,
        model_name: str,
        suffix: str = "",
        usage_text: str = "",
        usage_level: str = "ok",
    ) -> None:
        """Render the dim status footer line and the usage line."""
        line = format_status_footer(
            tokens_used=tokens_used,
            window_tokens=window_tokens,
            mode=mode,
            provider_name=provider_name,
            model_name=model_name,
            suffix=suffix,
        )
        self.console.print(Text(line, style="dim"))
        if usage_text:
            style = {"warn": "yellow", "cap": "red"}.get(usage_level, "dim")
            self.console.print(Text(usage_text, style=style))

    def on_event(self, event: Event) -> None:
        """Handle an EventBus event."""
        if isinstance(event, ProviderCallStarted):
            self.spinner.start(label=event.label)
        elif isinstance(event, ProviderCallFinished):
            self.spinner.stop()
        elif isinstance(event, ThinkingDelta):
            self.spinner.stop()
            if event.text:
                self._thinking_parts.append(event.text)
        elif isinstance(event, (ToolRequested, PermissionNeeded)):
            self.spinner.stop()
            if isinstance(event, ToolRequested):
                self._tool_risks[event.call.id] = event.risk
        elif isinstance(event, ToolFinished):
            self.spinner.stop()
            self._flush_thinking(title="Thinking", border_style="dim")
            risk = self._tool_risks.pop(event.call.id, None)
            self.on_tool_activity(event.call, event.result, risk=risk)
        elif isinstance(event, ContextNotice):
            self.spinner.stop()
            self._flush_thinking(title="Thinking", border_style="dim")
            safe_msg = mask_secrets(event.message, self.extra_secrets)
            self.console.print(Text.assemble(("[context] ", "yellow"), safe_msg))
        elif isinstance(event, TaskFinished):
            self.spinner.stop()
            border = "green" if event.reason == "done" else "yellow"
            if self._thinking_parts:
                self._flush_thinking(title="Butter", border_style=border)
            elif not self._rendered_any_text and event.text:
                safe_text = mask_secrets(event.text, self.extra_secrets)
                self.console.print(
                    Panel(
                        Text(safe_text),
                        title="Butter",
                        title_align="left",
                        border_style=border,
                    )
                )
                self._rendered_any_text = True

    def end_turn(self, result_text: str = "") -> None:
        """Flush any remaining buffered text at the end of a turn."""
        self.spinner.stop()
        if self._thinking_parts:
            self._flush_thinking(title="Butter", border_style="green")
        elif not self._rendered_any_text and result_text:
            safe_text = mask_secrets(result_text, self.extra_secrets)
            self.console.print(
                Panel(Text(safe_text), title="Butter", title_align="left", border_style="green")
            )
            self._rendered_any_text = True

    def on_cancel(self) -> None:
        """Render cancellation notice."""
        self.spinner.stop()
        self._thinking_parts.clear()
        self.console.print(Text("[Generation cancelled by user]", style="red"))

    def render_diff(self, old_text: str, new_text: str, path: str = "file") -> None:
        """Render a diff panel adapted to the active console width."""
        renderable = _render_diff(
            old_text, new_text, path=path, width=_console_width(self.console)
        )
        self.console.print(
            Panel(
                renderable,
                title=f"[yellow]DIFF[/yellow] · {path}",
                title_align="left",
                border_style="yellow",
            )
        )

    def render_diff_preview(self, diff_text: str, title: str = "Diff Preview") -> None:
        """Render an existing unified-diff string adapted to console width."""
        renderable = _render_unified_diff_text(
            diff_text, width=_console_width(self.console)
        )
        self.console.print(
            Panel(
                renderable,
                title=title,
                title_align="left",
                border_style="yellow",
            )
        )
