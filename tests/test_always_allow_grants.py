"""Tests for session-scoped always-allow ([a]) grants (Session 2.12)."""

from __future__ import annotations

import io
from pathlib import Path
from typing import Any

from butter.cli import build_agent, handle_grants_command, run_interactive_chat
from butter.core import Message, ToolCall
from butter.permissions import NeedsAsk, PermissionEngine, PermissionPolicy
from butter.providers import FakeProvider


def test_always_allow_on_edit_file_silences_edit_prompts_only(tmp_path: Path) -> None:
    """Done when: [a] on edit_file silences edit prompts only."""
    (tmp_path / "a.py").write_text("x = 1\n", encoding="utf-8")
    (tmp_path / "b.py").write_text("y = 1\n", encoding="utf-8")
    (tmp_path / ".env").write_text("SECRET=1\n", encoding="utf-8")

    prompts_seen: list[str] = []
    choices = iter(["a", "n", "n", "n"])

    def prompt_fn(ask: NeedsAsk) -> Any:
        prompts_seen.append(ask.tool_name)
        return next(choices)

    provider = FakeProvider(
        responses=[
            # 1. edit_file on a.py -> prompts, user chooses [a]
            Message(
                role="assistant",
                content="",
                tool_calls=[
                    ToolCall(
                        id="c1",
                        name="edit_file",
                        arguments={"path": "a.py", "old_text": "x = 1", "new_text": "x = 2"},
                    )
                ],
            ),
            # 2. edit_file on b.py -> NO prompt (silenced by [a] grant)
            Message(
                role="assistant",
                content="",
                tool_calls=[
                    ToolCall(
                        id="c2",
                        name="edit_file",
                        arguments={"path": "b.py", "old_text": "y = 1", "new_text": "y = 2"},
                    )
                ],
            ),
            # 3. write_file -> STILL prompts!
            Message(
                role="assistant",
                content="",
                tool_calls=[
                    ToolCall(
                        id="c3",
                        name="write_file",
                        arguments={"path": "c.py", "content": "z = 3\n"},
                    )
                ],
            ),
            # 4. run_command -> STILL prompts!
            Message(
                role="assistant",
                content="",
                tool_calls=[
                    ToolCall(
                        id="c4",
                        name="run_command",
                        arguments={"command": "echo hi"},
                    )
                ],
            ),
            # 5. Another edit_file on b.py -> STILL no prompt (resets consecutive failure count)
            Message(
                role="assistant",
                content="",
                tool_calls=[
                    ToolCall(
                        id="c4b",
                        name="edit_file",
                        arguments={"path": "b.py", "old_text": "y = 2", "new_text": "y = 3"},
                    )
                ],
            ),
            # 6. edit_file on .env -> STILL prompts (sensitive file overrides [a] grant)!
            Message(
                role="assistant",
                content="",
                tool_calls=[
                    ToolCall(
                        id="c5",
                        name="edit_file",
                        arguments={"path": ".env", "old_text": "SECRET=1", "new_text": "SECRET=2"},
                    )
                ],
            ),
            Message(role="assistant", content="Done testing grants."),
        ]
    )

    agent = build_agent(workspace_path=tmp_path, provider=provider, mode="ask", prompt_fn=prompt_fn)
    res = agent.run("Test grants")

    assert res.finish_reason == "done"
    assert (tmp_path / "a.py").read_text(encoding="utf-8") == "x = 2\n"
    assert (tmp_path / "b.py").read_text(encoding="utf-8") == "y = 3\n"
    assert not (tmp_path / "c.py").exists()
    assert (tmp_path / ".env").read_text(encoding="utf-8") == "SECRET=1\n"

    # Prompt order: edit_file (once), write_file, run_command, edit_file (.env)
    assert prompts_seen == ["edit_file", "write_file", "run_command", "edit_file"]


def test_grants_are_session_only_not_persisted_to_disk(tmp_path: Path) -> None:
    (tmp_path / "f.py").write_text("v = 1\n", encoding="utf-8")

    # Session 1 grants [a] on edit_file
    a1 = build_agent(
        workspace_path=tmp_path,
        provider=FakeProvider(responses=["ok"]),
        prompt_fn=lambda _: "a",
    )
    r1 = a1.executor.run(
        "edit_file", {"path": "f.py", "old_text": "v = 1", "new_text": "v = 2"}
    )
    assert r1.ok is True

    # Session 2 starts fresh -> must prompt again (no persisted grant)
    prompts_s2: list[str] = []
    a2 = build_agent(
        workspace_path=tmp_path,
        provider=FakeProvider(responses=["ok"]),
        prompt_fn=lambda ask: (prompts_s2.append(ask.tool_name) or "n"),  # type: ignore[func-returns-value]
    )
    r2 = a2.executor.run(
        "edit_file", {"path": "f.py", "old_text": "v = 2", "new_text": "v = 3"}
    )
    assert r2.ok is False
    assert prompts_s2 == ["edit_file"]


def test_grants_command_lists_and_clears_grants(tmp_path: Path) -> None:
    (tmp_path / "f.py").write_text("v = 1\n", encoding="utf-8")
    provider = FakeProvider(responses=["ok"])
    agent = build_agent(workspace_path=tmp_path, provider=provider, prompt_fn=lambda _: "a")
    assert isinstance(agent.executor.policy, PermissionEngine)

    out = io.StringIO()
    assert handle_grants_command(agent, "", output=out) is True
    assert "No active session grants" in out.getvalue()

    agent.executor.run("edit_file", {"path": "f.py", "old_text": "v = 1", "new_text": "v = 2"})
    out.truncate(0)
    out.seek(0)
    assert handle_grants_command(agent, "", output=out) is True
    assert "edit_file" in out.getvalue()

    inputs = iter(["/grants", "/grants clear", "exit"])
    rc = run_interactive_chat(agent=agent, new_session=True, input_fn=lambda _: next(inputs))
    assert rc == 0
    assert agent.executor.policy.grants == {}

    # Non-engine policy fallback
    agent_plain = build_agent(
        workspace_path=tmp_path,
        provider=FakeProvider(responses=["ok"]),
        policy=PermissionPolicy(),
    )
    out2 = io.StringIO()
    assert handle_grants_command(agent_plain, "", output=out2) is False
    assert "does not support session grants" in out2.getvalue()
