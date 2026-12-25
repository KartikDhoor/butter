"""Tests for TokenEstimator, provider-usage calibration, and /context (Session 3.5)."""

from __future__ import annotations

import io
from pathlib import Path
from typing import Any

import pytest

from butter.agent import (
    TokenEstimator,
    compute_context_budget,
    format_context_table,
)
from butter.cli import build_agent, handle_context_command
from butter.core import Message
from butter.providers import FakeProvider
from butter.providers.base import ChatResponse, Usage
from butter.rules import RulesLoader


class _UsageFakeProvider(FakeProvider):
    """FakeProvider subclass that attaches explicit Usage prompt_tokens to responses."""

    def __init__(self, responses: list[Message], prompt_tokens: int) -> None:
        super().__init__(responses=responses)
        self.model = "test-model:7b"
        self._prompt_tokens = prompt_tokens

    def chat(self, *args: Any, **kwargs: Any) -> ChatResponse:
        resp = super().chat(*args, **kwargs)
        resp.usage = Usage(prompt_tokens=self._prompt_tokens, completion_tokens=10, total_tokens=10)
        return resp


def test_token_estimator_baseline_and_rolling_calibration() -> None:
    """TokenEstimator uses len/3.5 baseline and calibrates rolling factor per model."""
    est = TokenEstimator()
    assert est.raw_estimate("") == 0
    assert est.raw_estimate("abcdefg") == 2  # ceil(7 / 3.5) = 2
    assert est.get_factor("m1") == 1.0

    # Provider reports 200 tokens when 100 were estimated -> factor shifts up (1.3)
    f1 = est.calibrate("m1", estimated_prompt_tokens=100, actual_prompt_tokens=200)
    assert pytest.approx(f1, abs=1e-6) == 1.3
    assert est.get_factor("m2") == 1.0  # per-model isolation
    assert est.get_factor(None) == 1.0
    assert est.last_sample(None) is None
    assert est.calibrate("", 100, 200) == 1.0
    assert est.last_sample("m1") == (100, 200)
    assert est.estimate_text("abcdefg", model="m1") == 3  # ceil(2 * 1.3) = 3


def test_agent_calibrates_from_provider_usage_and_computes_budget(tmp_path: Path) -> None:
    """Agent.run() calibrates TokenEstimator from ChatResponse.usage and populates /context."""
    ws = tmp_path / "ws"
    ws.mkdir()
    provider = _UsageFakeProvider(
        responses=[Message(role="assistant", content="Hello from Butter.")],
        prompt_tokens=900,
    )
    loader = RulesLoader(workspace_root=ws, global_rules_dir=tmp_path / "g")
    agent = build_agent(workspace_path=ws, provider=provider, rules_loader=loader)

    res = agent.run("Say hi.")
    assert res.finish_reason == "done"
    assert agent.token_estimator.last_sample("test-model:7b") is not None
    assert agent.token_estimator.get_factor("test-model:7b") != 1.0

    report = compute_context_budget(agent, window_tokens=8192)
    assert [z.name for z in report.zones] == [
        "System prompt",
        "Rules",
        "Tool definitions",
        "Memory",
        "Pinned checklist",
        "Output reserve",
        "Conversation history",
    ]
    assert report.window_tokens == 8192
    assert report.total_used_tokens > 0

    out = io.StringIO()
    assert handle_context_command(agent, window_tokens=8192, output=out) is True
    rendered = out.getvalue()
    assert rendered.strip() == format_context_table(report).strip()
    assert "System prompt" in rendered
    assert "Conversation history" in rendered
    assert "Last provider usage sample:" in rendered


def test_main_context_command_prints_live_budget_table(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """/context through cli.main() prints the live budget table."""
    from butter import cli as cli_mod

    ws = tmp_path / "ws"
    ws.mkdir()

    inputs = iter(["/context", "exit"])
    monkeypatch.setattr("builtins.input", lambda _prompt="": next(inputs))
    rc = cli_mod.main(["--workspace", str(ws), "chat"])
    assert rc == 0

    out = capsys.readouterr().out
    assert "Context Budget (" in out
    assert "System prompt" in out
    assert "Rules" in out
    assert "Tool definitions" in out
    assert "Output reserve" in out
    assert "Conversation history" in out
    assert "Remaining headroom:" in out
