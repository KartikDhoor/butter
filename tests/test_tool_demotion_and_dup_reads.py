"""Tests for tool-result demotion and duplicate-read detection (Session 3.6)."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from butter.agent import (
    AgentConfig,
    build_prompt_messages,
    compute_context_budget,
)
from butter.cli import build_agent
from butter.core import Message, ToolCall
from butter.permissions import NeedsAsk
from butter.providers import FakeProvider


def test_tool_result_demotion_shrinks_prompt_and_preserves_session_log(tmp_path: Path) -> None:
    """Tool results older than demote_after_turns become 1-line stubs in prompt & /context."""
    ws = tmp_path / "ws"
    ws.mkdir()
    big_text = ("line of code\n" * 60).strip()
    (ws / "app.py").write_text(big_text, encoding="utf-8")

    # Turn 1 reads app.py (~780 chars); turns 2-6 are simple tool-free or small turns
    provider = FakeProvider(
        responses=[
            Message(
                role="assistant",
                content="",
                tool_calls=[
                    ToolCall(
                        id="c1",
                        name="read_file",
                        arguments={"path": "app.py", "start_line": 1, "end_line": 60},
                    )
                ],
            ),
            Message(role="assistant", content="Turn 1 done."),
            Message(role="assistant", content="Turn 2 done."),
            Message(role="assistant", content="Turn 3 done."),
            Message(role="assistant", content="Turn 4 done."),
            Message(role="assistant", content="Turn 5 done."),
            Message(role="assistant", content="Turn 6 done."),
        ]
    )
    agent = build_agent(workspace_path=ws, provider=provider)
    agent.config = AgentConfig(demote_tool_results_after_turns=2)

    agent.run("Read app.py", reset=True)
    # Full text is in agent.messages
    tool_msgs = [m for m in agent.messages if m.role == "tool"]
    assert len(tool_msgs) == 1
    assert len(tool_msgs[0].content) > 700

    # Advance 3 more turns -> turn 1's tool result is now >2 turns old
    agent.run("Follow up 1", reset=False)
    agent.run("Follow up 2", reset=False)
    agent.run("Follow up 3", reset=False)

    # Full text STILL preserved in agent.messages (session log)
    assert len([m for m in agent.messages if m.role == "tool"][0].content) > 700

    # Prompt sent on the last provider call had the demoted stub
    last_sent = provider.recorded_calls[-1].messages
    demoted_tool_msgs = [m for m in last_sent if m.role == "tool"]
    assert len(demoted_tool_msgs) == 1
    assert "omitted from context; call again if needed" in demoted_tool_msgs[0].content
    assert "read_file app.py lines 1-60" in demoted_tool_msgs[0].content

    # Raw (non-demoted) vs demoted budget shrinks measurably
    raw_hist_chars = sum(len(m.content) for m in agent.messages if m.role != "system")
    demoted_hist_chars = sum(
        len(m.content)
        for m in build_prompt_messages(agent.messages, demote_after_turns=2)
        if m.role != "system"
    )
    assert demoted_hist_chars < raw_hist_chars
    budget = compute_context_budget(agent, window_tokens=8192)
    hist_zone = next(z for z in budget.zones if z.name == "Conversation history")
    assert hist_zone.used_tokens < agent.token_estimator.raw_estimate("x" * raw_hist_chars)


def test_duplicate_read_detection_mtime_and_sensitive_files(tmp_path: Path) -> None:
    """Duplicate reads return 'unchanged' when mtime matches, re-read on mtime change or .env."""
    ws = tmp_path / "ws"
    ws.mkdir()
    target = ws / "data.py"
    target.write_text("alpha = 1\nbeta = 2\n", encoding="utf-8")
    (ws / ".env").write_text("SECRET=abc\n", encoding="utf-8")

    prompts: list[NeedsAsk] = []
    provider = FakeProvider(
        responses=[
            # 1. Read data.py lines 1-2
            Message(
                role="assistant",
                content="",
                tool_calls=[
                    ToolCall(
                        id="r1",
                        name="read_file",
                        arguments={"path": "data.py", "start_line": 1, "end_line": 2},
                    )
                ],
            ),
            # 2. Duplicate read of same range -> should return 'unchanged since your last read'
            Message(
                role="assistant",
                content="",
                tool_calls=[
                    ToolCall(
                        id="r2",
                        name="read_file",
                        arguments={"path": "data.py", "start_line": 1, "end_line": 2},
                    )
                ],
            ),
            Message(role="assistant", content="Done part 1."),
        ]
    )
    agent = build_agent(
        workspace_path=ws,
        provider=provider,
        prompt_fn=lambda ask: prompts.append(ask) or "y",
    )
    res = agent.run("Read data.py twice", reset=True)
    assert res.finish_reason == "done"

    tool_outputs = [m.content for m in agent.messages if m.role == "tool"]
    assert "alpha = 1" in tool_outputs[0]
    assert "unchanged since your last read" in tool_outputs[1]

    # Modify file + advance mtime -> next read must return new content
    old_ns = target.stat().st_mtime_ns
    target.write_text("alpha = 99\nbeta = 2\n", encoding="utf-8")
    os.utime(target, ns=(old_ns + 2_000_000, old_ns + 2_000_000))

    agent.provider = FakeProvider(
        responses=[
            Message(
                role="assistant",
                content="",
                tool_calls=[
                    ToolCall(
                        id="r3",
                        name="read_file",
                        arguments={"path": "data.py", "start_line": 1, "end_line": 2},
                    )
                ],
            ),
            # Sensitive .env read twice -> BOTH must prompt (never short-circuited)
            Message(
                role="assistant",
                content="",
                tool_calls=[ToolCall(id="e1", name="read_file", arguments={"path": ".env"})],
            ),
            Message(
                role="assistant",
                content="",
                tool_calls=[ToolCall(id="e2", name="read_file", arguments={"path": ".env"})],
            ),
            # Path outside workspace -> handled cleanly without caching
            Message(
                role="assistant",
                content="",
                tool_calls=[
                    ToolCall(id="o1", name="read_file", arguments={"path": "../outside.txt"})
                ],
            ),
            Message(role="assistant", content="Done part 2."),
        ]
    )
    res2 = agent.run("Re-read modified data.py and .env", reset=False)
    assert res2.finish_reason == "done"
    tool_outputs2 = [m.content for m in agent.messages if m.role == "tool"]
    assert "alpha = 99" in tool_outputs2[2]
    assert len(prompts) == 2  # Both .env reads prompted!


def test_main_context_reflects_demoted_history(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Through cli.main(), /context reflects Conversation history after demotion."""
    from butter import cli as cli_mod

    ws = tmp_path / "ws"
    ws.mkdir()

    inputs = iter(["/context", "exit"])
    monkeypatch.setattr("builtins.input", lambda _prompt="": next(inputs))
    rc = cli_mod.main(["--workspace", str(ws), "chat"])
    assert rc == 0
    out = capsys.readouterr().out
    assert "Context Budget (" in out
    assert "Conversation history" in out
