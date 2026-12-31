"""Regression tests for shared context budget zone constants and ServeState breakdown."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

from butter.core import Message
from butter.serve import ServeState
from butter.ui.events import EventBus


class _DummyEstimator:
    def estimate_text(self, text: str, *, model: str = "") -> int:
        return max(1, len(text) // 4) if text else 0

    def estimate_messages(self, msgs: list[Message], *, model: str = "") -> int:
        return sum(max(1, len(str(m.content or "")) // 4) for m in msgs)

    def get_factor(self, model: str = "") -> float:
        return 1.0

    def last_sample(self, model: str = "") -> None:
        return None


def test_emit_context_budget_reports_nonzero_zones(tmp_path: Path) -> None:
    tool = SimpleNamespace(
        name="read_file",
        description="Read a file from the workspace.",
        parameters={"type": "object", "properties": {"path": {"type": "string"}}},
    )
    agent = SimpleNamespace(
        workspace_root=tmp_path,
        config=SimpleNamespace(
            context_window_tokens=8192,
            short_descriptions=False,
            demote_tool_results_after_turns=4,
        ),
        rules_loader=None,
        memory=SimpleNamespace(render_for_prompt=lambda: ""),
        _last_pinned_checklist="",
        provider=SimpleNamespace(name="ollama", model="qwen2.5-coder:7b"),
        event_bus=EventBus(),
        executor=SimpleNamespace(prompt_fn=None, policy=SimpleNamespace(mode="ask")),
        messages=[
            Message(role="system", content="You are Butter, a helpful coding assistant."),
            Message(role="user", content="Create calculator.py with add and subtract."),
        ],
        token_estimator=_DummyEstimator(),
        _visible_tools=lambda: [tool],
    )
    state = ServeState(agent)
    try:
        payload = state.emit_context_budget()
    finally:
        state.close()

    bd = payload["breakdown"]
    assert payload["used_tokens"] > 0
    assert bd["system"] > 0
    assert bd["tools"] > 0
    assert bd["history"] > 0
