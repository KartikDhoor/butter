"""Tests for the pinned task checklist (Session 7.10)."""

from __future__ import annotations

from pathlib import Path

from butter.agent.budget import compact_messages, compute_context_budget
from butter.cli import build_agent
from butter.core import Message, ToolCall
from butter.providers import FakeProvider
from butter.tools import BackupStore, TaskChecklist


def test_single_file_task_never_creates_the_plan_file(tmp_path: Path) -> None:
    checklist = TaskChecklist(tmp_path)
    checklist.begin_task("t-1")

    assert checklist.record("a.py", "edited") is False
    assert not checklist.path.exists()
    pinned = checklist.render_pinned()
    assert pinned.startswith("Pinned task checklist")
    assert "[x] a.py edited" in pinned


def test_second_file_creates_the_plan_file(tmp_path: Path) -> None:
    checklist = TaskChecklist(tmp_path)
    checklist.begin_task("t-1")
    checklist.record("a.py", "edited")

    assert checklist.record("b.py", "created") is True
    content = checklist.path.read_text(encoding="utf-8")
    assert "task: t-1" in content
    assert "[x] a.py" in content
    assert "[x] b.py" in content
    assert "created" in content


def test_updates_are_mechanical_and_idempotent(tmp_path: Path) -> None:
    checklist = TaskChecklist(tmp_path)
    checklist.begin_task("t-2")
    checklist.record("a.py", "edited")
    checklist.record("b.py", "edited")
    revision = checklist.revision

    assert checklist.record("a.py", "created") is True
    assert checklist.revision > revision
    assert len(checklist.items) == 2
    assert any(item.status == "created" for item in checklist.items)
    assert checklist.path.read_text(encoding="utf-8").count("[x] a.py") == 1


def test_end_task_clears_the_file(tmp_path: Path) -> None:
    checklist = TaskChecklist(tmp_path)
    checklist.begin_task("t-3")
    checklist.record("a.py")
    checklist.record("b.py")

    assert checklist.end_task() is True
    assert not checklist.path.exists()
    assert checklist.end_task() is False


def test_deleted_plan_file_is_rebuilt_on_the_next_write(tmp_path: Path) -> None:
    checklist = TaskChecklist(tmp_path)
    checklist.begin_task("t-4")
    checklist.record("a.py")
    checklist.record("b.py")
    checklist.path.unlink()

    assert checklist.record("c.py") is True
    content = checklist.path.read_text(encoding="utf-8")
    assert "a.py" in content and "b.py" in content and "c.py" in content


def test_plan_file_is_rebuilt_from_the_backup_index(tmp_path: Path) -> None:
    store = BackupStore(workspace_root=tmp_path, session_id="plan")
    (tmp_path / "x.py").write_text("x = 1\n", encoding="utf-8")
    (tmp_path / "y.py").write_text("y = 1\n", encoding="utf-8")
    store.begin_task("t-5")
    store.create_backup(tmp_path / "x.py", tool_name="edit_file")
    store.create_backup(tmp_path / "y.py", tool_name="edit_file")

    checklist = TaskChecklist(tmp_path, backup_store=store)
    checklist.begin_task("t-5")
    assert checklist.record("z.py") is True

    content = checklist.path.read_text(encoding="utf-8")
    assert "x.py" in content and "y.py" in content and "z.py" in content


def test_pinned_overflow_collapses_oldest_done_items(tmp_path: Path) -> None:
    checklist = TaskChecklist(tmp_path)
    checklist.begin_task("t-6")
    for index in range(6):
        checklist.record(f"services/module_{index}_with_a_long_name.py", "edited")

    rendered = checklist.render_pinned(max_tokens=8)

    assert "more files done" in rendered
    assert len(rendered) < len(checklist.render_pinned(max_tokens=150))
    assert "services/module_5_with_a_long_name.py" in rendered


def test_pinned_render_lists_pending_targets(tmp_path: Path) -> None:
    checklist = TaskChecklist(tmp_path)
    checklist.begin_task("t-7")
    checklist.record("a.py")
    checklist.add_target("tests/test_a.py")

    rendered = checklist.render_pinned()
    assert "[ ] tests/test_a.py pending" in rendered
    assert "[x] a.py edited" in rendered


def test_agent_checks_off_files_and_clears_at_task_end(tmp_path: Path) -> None:
    provider = FakeProvider(
        responses=[
            Message(
                role="assistant",
                content="",
                tool_calls=[
                    ToolCall(
                        id="c1",
                        name="write_file",
                        arguments={"path": "a.py", "content": "a = 1\n"},
                    ),
                    ToolCall(
                        id="c2",
                        name="write_file",
                        arguments={"path": "b.py", "content": "b = 1\n"},
                    ),
                ],
            ),
            Message(role="assistant", content="Created both files."),
        ]
    )
    agent = build_agent(
        workspace_path=tmp_path,
        provider=provider,
        prompt_fn=lambda ask: "y",
    )
    snapshots: list[tuple[bool, int]] = []

    def _activity(call: ToolCall, result: object) -> None:
        snapshots.append((agent.checklist.path.exists(), len(agent.checklist.items)))

    result = agent.run("create two files", on_tool_activity=_activity)

    assert result.finish_reason == "done"
    assert snapshots[0] == (False, 1)
    assert snapshots[1] == (True, 2)
    plan_text = ""
    assert not agent.checklist.path.exists()
    assert plan_text == ""
    assert all(entry.task_id for entry in agent.backup_store.list_entries())
    assert agent.backup_store.last_task_id is not None
    agent.mcp_manager.close()


def test_compaction_keeps_the_pinned_block_and_excludes_it_from_the_summary(
    tmp_path: Path,
) -> None:
    provider = FakeProvider(responses=["Goal: refactor three files. Files: a.py, b.py."])
    agent = build_agent(workspace_path=tmp_path, provider=provider)
    agent.checklist.begin_task("t-8")
    agent.checklist.record("a.py", "edited")
    agent.checklist.record("b.py", "edited")

    middle = [
        Message(role="assistant", content="working step 1"),
        Message(role="assistant", content="working step 2"),
        Message(role="user", content="carry on"),
        Message(role="assistant", content="working step 3"),
        Message(role="assistant", content="working step 4"),
    ]
    agent.messages = [
        Message(role="system", content=agent.build_system_prompt()),
        Message(role="user", content="refactor a.py and b.py"),
        *middle,
        Message(role="user", content="keep going"),
        Message(role="assistant", content="almost done"),
        Message(role="user", content="finish it"),
    ]

    result = compact_messages(agent, force=True, keep_recent_turns=1)

    assert result.compacted is True
    assert "Pinned task checklist" in agent.messages[0].content
    summarizer_input = provider.recorded_calls[-1].messages
    assert not any("Pinned task checklist" in msg.content for msg in summarizer_input)
    agent.mcp_manager.close()


def test_context_budget_reports_the_pinned_zone(tmp_path: Path) -> None:
    agent = build_agent(
        workspace_path=tmp_path,
        provider=FakeProvider(responses=["ok"]),
    )
    agent.checklist.begin_task("t-9")
    agent.checklist.record("a.py", "edited")
    agent.checklist.record("b.py", "edited")

    report = compute_context_budget(agent)
    pinned = next(zone for zone in report.zones if zone.name == "Pinned checklist")
    assert pinned.used_tokens > 0
    assert pinned.used_tokens <= pinned.budget_tokens
    assert pinned.share_pct > 0
    agent.mcp_manager.close()
