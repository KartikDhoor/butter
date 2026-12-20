"""Tests for Session 5.1 EventBus refactor and no-print agent loop."""

from __future__ import annotations

import ast
from pathlib import Path

from butter.cli import build_agent, run_single_task
from butter.core import Message, Risk, ToolCall
from butter.providers.fake import FakeProvider
from butter.ui import (
    ContextNotice,
    Event,
    EventBus,
    TaskFinished,
    ThinkingDelta,
    ToolFinished,
    ToolRequested,
)


def test_event_bus_subscribe_emit_and_unsubscribe() -> None:
    """EventBus dispatches in order, ignores duplicate subscriptions, and supports unsubscribe."""
    bus = EventBus()
    seen: list[str] = []

    def _sub(event: Event) -> None:
        if isinstance(event, ContextNotice):
            seen.append(event.message)

    unsub = bus.subscribe(_sub)
    bus.subscribe(_sub)  # idempotent
    bus.emit(ContextNotice(message="one"))
    unsub()
    bus.emit(ContextNotice(message="two"))
    assert seen == ["one"]


def test_agent_loop_emits_typed_events_and_no_prints(tmp_path: Path) -> None:
    """Agent.run emits ThinkingDelta, ToolRequested, ToolFinished, and TaskFinished."""
    (tmp_path / "hello.txt").write_text("hi\n", encoding="utf-8")
    fake = FakeProvider(
        responses=[
            Message(
                role="assistant",
                content="",
                tool_calls=[ToolCall(id="c1", name="read_file", arguments={"path": "hello.txt"})],
            ),
            Message(role="assistant", content="Done reading."),
        ]
    )
    agent = build_agent(workspace_path=tmp_path, provider=fake, prompt_fn=None)
    events: list[Event] = []
    agent.event_bus.subscribe(events.append)

    res = agent.run("Read hello.txt")
    assert res.finish_reason == "done"
    assert any(isinstance(e, ToolRequested) and e.call.name == "read_file" for e in events)
    req = next(e for e in events if isinstance(e, ToolRequested))
    assert req.risk == Risk.READ
    assert any(isinstance(e, ToolFinished) and e.result.ok for e in events)
    assert any(isinstance(e, ThinkingDelta) for e in events)
    assert isinstance(events[-1], TaskFinished)
    assert events[-1].reason == "done"
    assert events[-1].tool_calls_count == 1


def test_agent_package_contains_no_print_calls() -> None:
    """Session 5.1 rule: prints are banned inside src/butter/agent/."""
    agent_dir = Path("src/butter/agent")
    for py_file in agent_dir.glob("*.py"):
        tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=str(py_file))
        for node in ast.walk(tree):
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
                assert node.func.id != "print", f"Forbidden print() in {py_file}:{node.lineno}"


def test_run_single_task_preserves_plain_format_via_event_bus(
    tmp_path: Path, capsys: object
) -> None:
    """Single-task mode routes through EventBus while locking exact plain output format."""
    (tmp_path / "a.txt").write_text("alpha\n", encoding="utf-8")
    fake = FakeProvider(
        responses=[
            Message(
                role="assistant",
                content="",
                tool_calls=[ToolCall(id="c1", name="read_file", arguments={"path": "a.txt"})],
            ),
            Message(role="assistant", content="File says alpha."),
        ]
    )
    agent = build_agent(workspace_path=tmp_path, provider=fake, prompt_fn=None)
    rc = run_single_task(agent, "Read a.txt")
    assert rc == 0
    out = capsys.readouterr().out  # type: ignore[attr-defined]
    assert "[tool] read_file(" in out
    assert "File says alpha." in out
