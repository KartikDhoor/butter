"""Tests for the elapsed-time spinner (Session 5.4)."""

from __future__ import annotations

import threading
import time
from pathlib import Path
from typing import Any

import pytest
from rich.console import Console

from butter.agent import Agent, AgentConfig
from butter.core import Message, Risk, ToolCall, ToolResult
from butter.permissions import PermissionEngine
from butter.providers.base import ChatResponse, Provider
from butter.tools import ToolExecutor, ToolRegistry
from butter.ui.events import (
    EventBus,
    PermissionNeeded,
    ProviderCallFinished,
    ProviderCallStarted,
)
from butter.ui.spinner import ElapsedSpinner
from butter.ui.tui import RichRenderer


class _SlowFakeProvider(Provider):
    """Fake provider that delays before emitting deltas or raising."""

    name = "slow-fake"
    model = "slow-model"

    def __init__(
        self,
        delay: float = 0.25,
        deltas: list[str] | None = None,
        error: Exception | None = None,
    ) -> None:
        self.delay = delay
        self.deltas = deltas or ["Hello from slow provider."]
        self.error = error

    def chat(
        self,
        messages: list[Message],
        tools: list[Any],
        on_delta: Any = None,
        cancel: threading.Event | None = None,
    ) -> ChatResponse:
        time.sleep(self.delay)
        if cancel is not None and cancel.is_set():
            return ChatResponse(
                message=Message(role="assistant", content=""),
                finish_reason="cancelled",
            )
        if self.error is not None:
            raise self.error
        for d in self.deltas:
            if on_delta is not None:
                on_delta(d)
        return ChatResponse(
            message=Message(role="assistant", content="".join(self.deltas)),
            finish_reason="stop",
        )


def _make_agent(provider: Provider, bus: EventBus, tmp_path: Path) -> Agent:
    reg = ToolRegistry()
    engine = PermissionEngine(mode="ask")
    executor = ToolExecutor(reg, engine, tmp_path)
    return Agent(
        provider=provider,
        executor=executor,
        config=AgentConfig(max_turns=3),
        workspace_root=tmp_path,
        event_bus=bus,
    )


def test_elapsed_spinner_ticks_and_stops() -> None:
    console = Console(record=True, force_terminal=True, width=80)
    ticks: list[float] = []
    spinner = ElapsedSpinner(
        console,
        label="Thinking",
        interval=0.05,
        enabled=True,
        on_tick=ticks.append,
    )
    spinner.start()
    assert spinner.is_running
    # Idempotent start while already running
    spinner.start("Ignored")
    time.sleep(0.18)
    spinner.stop()
    assert not spinner.is_running
    # Idempotent stop
    spinner.stop()
    assert spinner.tick_count >= 2
    assert len(ticks) >= 2
    assert ticks == sorted(ticks)


def test_elapsed_spinner_disabled_noop() -> None:
    console = Console(record=True, force_terminal=False, width=80)
    spinner = ElapsedSpinner(console, enabled=False)
    spinner.start()
    assert not spinner.is_running
    spinner.stop()


def test_rich_renderer_spinner_stops_on_delta_and_renders_panel(tmp_path: Path) -> None:
    console = Console(record=True, force_terminal=True, width=80)
    bus = EventBus()
    renderer = RichRenderer(console=console, enable_spinner=True)
    # Speed up interval for deterministic test timing
    renderer.spinner.interval = 0.05
    bus.subscribe(renderer.on_event)

    provider = _SlowFakeProvider(delay=0.18, deltas=["Done thinking."])
    agent = _make_agent(provider, bus, tmp_path)
    res = agent.run("Say hi")

    assert res.finish_reason == "done"
    assert not renderer.spinner.is_running
    assert renderer.spinner.tick_count >= 1
    out = console.export_text()
    assert "Done thinking." in out
    assert "Butter" in out


def test_rich_renderer_spinner_stops_on_provider_error(tmp_path: Path) -> None:
    console = Console(record=True, force_terminal=True, width=80)
    bus = EventBus()
    renderer = RichRenderer(console=console, enable_spinner=True)
    renderer.spinner.interval = 0.05
    bus.subscribe(renderer.on_event)

    provider = _SlowFakeProvider(delay=0.12, error=RuntimeError("boom"))
    agent = _make_agent(provider, bus, tmp_path)

    with pytest.raises(RuntimeError, match="boom"):
        agent.run("Fail please")

    assert not renderer.spinner.is_running
    assert renderer.spinner.tick_count >= 1


def test_rich_renderer_spinner_stops_on_permission_and_cancel() -> None:
    console = Console(record=True, force_terminal=True, width=80)
    renderer = RichRenderer(console=console, enable_spinner=True)
    renderer.spinner.interval = 0.05

    renderer.on_event(ProviderCallStarted())
    assert renderer.spinner.is_running
    time.sleep(0.08)
    from queue import Queue

    renderer.on_event(
        PermissionNeeded(
            preview="write",
            risk=Risk.WRITE,
            tool_name="write_file",
            reply=Queue(),
        )
    )
    assert not renderer.spinner.is_running

    renderer.on_event(ProviderCallStarted())
    assert renderer.spinner.is_running
    renderer.on_cancel()
    assert not renderer.spinner.is_running
    assert "[Generation cancelled by user]" in console.export_text()

    renderer.on_event(ProviderCallStarted())
    assert renderer.spinner.is_running
    renderer.on_event(ProviderCallFinished())
    assert not renderer.spinner.is_running

    # Ensure ToolCall/ToolResult import stays exercised
    _ = ToolCall(id="1", name="read_file", arguments={})
    _ = ToolResult(ok=True, output="ok")
