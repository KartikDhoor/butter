"""Typed event bus for decoupling the agent loop from UI renderers (Session 5.1)."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from queue import Queue

from butter.core import Risk, ToolCall, ToolResult
from butter.permissions import PromptChoice


@dataclass(frozen=True)
class Event:
    """Base class for all agent and UI events."""


@dataclass(frozen=True)
class ThinkingDelta(Event):
    """Streamed text delta from the model."""

    text: str


@dataclass(frozen=True)
class ProviderCallStarted(Event):
    """Emitted right before a provider chat request begins."""

    label: str = "Thinking"


@dataclass(frozen=True)
class ProviderHeartbeat(Event):
    """Periodic heartbeat emitted while a provider call or tool is active."""

    stage: str
    elapsed_s: int
    model: str = ""


@dataclass(frozen=True)
class ProviderCallFinished(Event):
    """Emitted after a provider chat request returns, cancels, or errors."""


@dataclass(frozen=True)
class ErrorEvent(Event):
    """Emitted when an unrecoverable error occurs during a run or stream."""

    message: str
    details: str = ""


@dataclass(frozen=True)
class ToolRequested(Event):
    """Emitted before executing a tool call."""

    call: ToolCall
    risk: Risk | None = None


@dataclass(frozen=True)
class PermissionNeeded(Event):
    """Emitted when interactive user confirmation is required."""

    preview: str
    risk: Risk
    tool_name: str
    reply: Queue[PromptChoice]


@dataclass(frozen=True)
class ToolFinished(Event):
    """Emitted after a tool call completes or is blocked."""

    call: ToolCall
    result: ToolResult


@dataclass(frozen=True)
class ContextNotice(Event):
    """Emitted for compaction, retry, truncation, or budget notices."""

    message: str


@dataclass(frozen=True)
class TaskFinished(Event):
    """Emitted when Agent.run completes a task."""

    reason: str
    turns: int
    tool_calls_count: int
    text: str


EventCallback = Callable[[Event], None]


class EventBus:
    """Synchronous publish/subscribe event bus."""

    def __init__(self) -> None:
        self._subscribers: list[EventCallback] = []

    def subscribe(self, callback: EventCallback) -> Callable[[], None]:
        """Register a callback and return an unsubscribe function."""
        if callback not in self._subscribers:
            self._subscribers.append(callback)
        return lambda: self.unsubscribe(callback)

    def unsubscribe(self, callback: EventCallback) -> None:
        """Remove a previously registered callback if present."""
        if callback in self._subscribers:
            self._subscribers.remove(callback)

    def emit(self, event: Event) -> None:
        """Dispatch an event to all subscribers in registration order."""
        for callback in list(self._subscribers):
            callback(event)


def format_tool_activity(call: ToolCall, result: ToolResult) -> str:
    """Format a one-line summary of tool execution for transparent display."""
    args_items = [f"{k}={v!r}" for k, v in call.arguments.items()]
    args_str = ", ".join(args_items)
    header = f"[tool] {call.name}({args_str})"

    if not result.ok:
        first_line = result.output.splitlines()[0] if result.output else "Unknown error"
        if len(first_line) > 80:
            first_line = first_line[:77] + "..."
        summary = f"       -> [error] {first_line}"
    else:
        lines = len(result.output.splitlines())
        chars = len(result.output)
        trunc = (
            f", truncated from {result.truncated_from}"
            if result.truncated_from
            else ""
        )
        summary = f"       -> ok ({lines} lines, {chars} chars{trunc})"

    return f"\n{header}\n{summary}"
