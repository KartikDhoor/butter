"""Tests for context compaction (model summary + mechanical fallback) (Session 3.7)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from butter.agent import COMPACTION_SUMMARY_PROMPT, AgentConfig, compact_messages
from butter.cli import build_agent
from butter.core import Message, ToolCall
from butter.providers import FakeProvider
from butter.providers.base import ChatResponse


class _CompactingFakeProvider(FakeProvider):
    """FakeProvider that handles COMPACTION_SUMMARY_PROMPT dynamically."""

    def __init__(
        self,
        responses: list[Message],
        summary_reply: str = "Goal: refactor app.py. Files touched: app.py. Remaining: add tests.",
        fail_summary: bool = False,
    ) -> None:
        super().__init__(responses=responses)
        self.summary_reply = summary_reply
        self.fail_summary = fail_summary
        self.summary_prompts_seen: list[str] = []

    def chat(self, messages: list[Message], *args: Any, **kwargs: Any) -> ChatResponse:
        if messages and COMPACTION_SUMMARY_PROMPT in messages[0].content:
            self.summary_prompts_seen.append(messages[0].content)
            if self.fail_summary:
                raise RuntimeError("Summarization model error")
            return ChatResponse(message=Message(role="assistant", content=self.summary_reply))
        return super().chat(messages, *args, **kwargs)


def test_soak_crosses_70_percent_and_compacts_with_model_summary(tmp_path: Path) -> None:
    """Soak test crossing 70% history budget triggers model compaction & emits notice."""
    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / "app.py").write_text("x = 1\n", encoding="utf-8")

    # 10 multi-turn interactions with ~120-char replies in a 1000-token window
    responses = [
        Message(
            role="assistant",
            content="",
            tool_calls=[ToolCall(id="c1", name="read_file", arguments={"path": "app.py"})],
        ),
        Message(role="assistant", content="Initial analysis complete. " + ("detail " * 18)),
    ]
    for i in range(2, 11):
        responses.append(
            Message(role="assistant", content=f"Turn {i} response: " + ("context " * 20))
        )

    provider = _CompactingFakeProvider(responses=responses)
    agent = build_agent(workspace_path=ws, provider=provider)
    agent.config = AgentConfig(
        context_window_tokens=1000,
        compaction_trigger_ratio=0.70,
        compaction_keep_turns=3,
    )

    notices: list[str] = []
    agent.run("First task: inspect app.py", reset=True, on_notice=notices.append)
    for i in range(2, 11):
        agent.run(
            f"Follow-up request {i}: " + ("info " * 15),
            reset=False,
            on_notice=notices.append,
        )

    assert notices, "Expected compaction notice once history crossed 70%"
    assert any(n.startswith("Compacted ") and n.endswith("turns into a summary.") for n in notices)
    assert provider.summary_prompts_seen
    # System prompt, first user message, [Conversation summary], and recent turns preserved
    assert agent.messages[0].role == "system"
    assert agent.messages[1].role == "user"
    assert agent.messages[1].content == "First task: inspect app.py"
    assert any(
        m.role == "system" and m.content.startswith("[Conversation summary]")
        for m in agent.messages
    )


def test_mechanical_fallback_on_summary_failure_or_garbage(tmp_path: Path) -> None:
    """If model summarization fails or returns garbage, mechanical fallback compacts cleanly."""
    ws = tmp_path / "ws"
    ws.mkdir()

    # Case 1: provider raises on summary call
    provider_err = _CompactingFakeProvider(responses=[], fail_summary=True)
    agent1 = build_agent(workspace_path=ws, provider=provider_err)
    agent1._touched_paths.append("src/main.py")
    agent1.messages = [
        Message(role="system", content=agent1.build_system_prompt()),
        Message(role="user", content="Goal: fix bug"),
    ]
    for i in range(1, 8):
        agent1.messages.append(Message(role="user", content=f"Step {i}: " + ("text " * 25)))
        agent1.messages.append(Message(role="assistant", content=f"Reply {i}: " + ("ans " * 25)))

    res1 = compact_messages(agent1, window_tokens=1000, keep_recent_turns=2, force=True)
    assert res1.compacted is True
    assert res1.method == "mechanical"
    assert "Compacted " in res1.notice
    assert res1.history_tokens_after < res1.history_tokens_before
    summary1 = next(m for m in agent1.messages if "[Conversation summary]" in m.content)
    assert "src/main.py" in summary1.content

    # Case 2: provider returns garbage ("!!") -> mechanical fallback
    provider_junk = _CompactingFakeProvider(responses=[], summary_reply="!!")
    agent2 = build_agent(workspace_path=ws, provider=provider_junk)
    agent2.messages = list(agent1.messages[:2]) + [
        Message(role="user", content=f"Old {i}: " + ("x " * 30)) for i in range(6)
    ]
    res2 = compact_messages(agent2, window_tokens=1000, keep_recent_turns=2, force=True)
    assert res2.compacted is True
    assert res2.method == "mechanical"


def test_main_compact_slash_command(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """/compact works through cli.main() and reports when nothing needs compaction."""
    from butter import cli as cli_mod

    ws = tmp_path / "ws"
    ws.mkdir()

    inputs = iter(["/compact", "exit"])
    monkeypatch.setattr("builtins.input", lambda _prompt="": next(inputs))
    rc = cli_mod.main(["--workspace", str(ws), "chat"])
    assert rc == 0
    out = capsys.readouterr().out
    assert "[context] Nothing to compact yet." in out

    # No-user-message edge case returns compacted=False cleanly
    agent = build_agent(workspace_path=ws, provider=FakeProvider(responses=[]))
    agent.messages = [Message(role="system", content="sys")]
    res = compact_messages(agent, force=True)
    assert res.compacted is False
    assert res.method == "none"


def test_compaction_never_orphans_tool_result(tmp_path: Path) -> None:
    """Compaction boundary aligns on user turns so no tool message is orphaned."""
    ws = tmp_path / "ws"
    ws.mkdir()
    provider = _CompactingFakeProvider(responses=[])
    agent = build_agent(workspace_path=ws, provider=provider)

    msgs: list[Message] = [
        Message(role="system", content=agent.build_system_prompt()),
        Message(role="user", content="Task 1"),
        Message(
            role="assistant",
            content="",
            tool_calls=[ToolCall(id="tc1", name="read_file", arguments={"path": "a.py"})],
        ),
        Message(role="tool", content="file a content", tool_call_id="tc1", tool_name="read_file"),
        Message(role="assistant", content="Read a.py."),
    ]
    for i in range(2, 6):
        tc_id = f"tc{i}"
        msgs.extend(
            [
                Message(role="user", content=f"Turn {i}"),
                Message(
                    role="assistant",
                    content="",
                    tool_calls=[
                        ToolCall(id=tc_id, name="read_file", arguments={"path": f"{i}.py"})
                    ],
                ),
                Message(
                    role="tool",
                    content=f"content {i} " * 20,
                    tool_call_id=tc_id,
                    tool_name="read_file",
                ),
                Message(role="assistant", content=f"Done {i}"),
            ]
        )

    agent.messages = msgs
    res = compact_messages(agent, window_tokens=1000, keep_recent_turns=2, force=True)
    assert res.compacted is True

    # Every remaining tool message must have a preceding assistant message with its tool_call_id
    seen_call_ids: set[str] = set()
    for msg in agent.messages:
        if msg.role == "assistant":
            for tc in msg.tool_calls:
                seen_call_ids.add(tc.id)
        elif msg.role == "tool":
            assert msg.tool_call_id in seen_call_ids


def test_budget_and_compaction_edge_cases(tmp_path: Path) -> None:
    """Cover edge branches in budget.py (demote<0, stub args, calibration, empty middle)."""
    from butter.agent import TokenEstimator, build_prompt_messages
    from butter.agent.budget import serialize_tools_for_budget

    # 1. demote_after_turns < 0 returns messages verbatim (line 59)
    msgs = [Message(role="user", content="hi"), Message(role="assistant", content="ok")]
    assert build_prompt_messages(msgs, demote_after_turns=-1) == msgs

    # 2. Tool message with no matching call_args (37->45) and empty call_args (39->41)
    long_out = "x" * 150
    demote_msgs = [
        Message(role="user", content="1"),
        Message(
            role="assistant",
            content="",
            tool_calls=[ToolCall(id="t_empty", name="list_files", arguments={})],
        ),
        Message(role="tool", content=long_out, tool_call_id="t_empty", tool_name="list_files"),
        Message(role="tool", content=long_out, tool_call_id="missing_id", tool_name="read_file"),
        Message(role="assistant", content="2"),
        Message(role="assistant", content="3"),
    ]
    prompt_view = build_prompt_messages(demote_msgs, demote_after_turns=1)
    assert "[list_files: 150 chars" in prompt_view[2].content
    assert "[read_file: 150 chars" in prompt_view[3].content

    # 3. Conservative calibration bias (0.95 <= observed < 1.0 -> clamped to 1.0, line 171)
    est = TokenEstimator()
    assert est.calibrate("m", estimated_prompt_tokens=100, actual_prompt_tokens=97) == 1.0

    # 4. serialize_tools_for_budget with non-Tool string fallback (line 186)
    assert "plain_tool" in serialize_tools_for_budget(["plain_tool"])

    # 5. compact_messages edge cases: empty middle (lines 344, 436), keep_recent_turns=0 (line 339),
    #    and _mechanical_summary extracting path from ToolCall in middle (lines 366-368)
    ws = tmp_path / "ws"
    ws.mkdir()
    agent = build_agent(
        workspace_path=ws,
        provider=_CompactingFakeProvider(responses=[], fail_summary=True),
    )
    agent.messages = [
        Message(role="system", content="sys"),
        Message(role="user", content="only one user turn"),
        Message(role="assistant", content="reply"),
    ]
    res_empty = compact_messages(agent, keep_recent_turns=4, force=True)
    assert res_empty.compacted is False

    agent.messages = [
        Message(role="system", content="sys"),
        Message(role="user", content="start"),
        Message(
            role="assistant",
            content="",
            tool_calls=[ToolCall(id="tc_mid", name="read_file", arguments={"path": "from_tc.py"})],
        ),
        Message(role="assistant", content="mid reply"),
    ]
    res_mech = compact_messages(agent, keep_recent_turns=0, force=True)
    assert res_mech.compacted is True
    assert res_mech.method == "mechanical"
    summary_msg = next(m for m in agent.messages if "[Conversation summary]" in m.content)
    assert "from_tc.py" in summary_msg.content
