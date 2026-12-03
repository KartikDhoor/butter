"""Unit and end-to-end tests for /undo command with diff confirmation (Session 2.7)."""

from __future__ import annotations

import io
from pathlib import Path

from butter.agent import Agent, AgentConfig
from butter.cli import handle_undo_command, run_interactive_chat
from butter.core import Message, ToolCall
from butter.permissions import PermissionEngine, WorkspaceGuard
from butter.providers import FakeProvider
from butter.tools import BackupStore, EditFileTool, ToolExecutor, ToolRegistry


def test_preview_restore_latest_overwritten_and_new_files(tmp_path: Path) -> None:
    store = BackupStore(workspace_root=tmp_path, session_id="prev_sess")
    assert store.preview_restore_latest() is None

    # 1. Existing file overwritten
    f1 = tmp_path / "app.py"
    f1.write_text("x = 1\n", encoding="utf-8")
    store.create_backup(f1, tool_name="edit_file")
    f1.write_text("x = 99\n", encoding="utf-8")

    res1 = store.preview_restore_latest()
    assert res1 is not None
    entry1, diff1 = res1
    assert entry1.target_path == "app.py"
    assert "-x = 99" in diff1
    assert "+x = 1" in diff1

    # 2. Newly created file (existed=False)
    f2 = tmp_path / "new.py"
    store.create_backup(f2, tool_name="write_file")
    f2.write_text("created = True\n", encoding="utf-8")

    res2 = store.preview_restore_latest()
    assert res2 is not None
    entry2, diff2 = res2
    assert entry2.target_path == "new.py"
    assert "-created = True" in diff2
    assert "delete newly created file" in diff2


def test_handle_undo_command_empty_cancel_eof_and_confirm(tmp_path: Path) -> None:
    store = BackupStore(workspace_root=tmp_path, session_id="undo_sess")
    out = io.StringIO()

    # Empty stack
    assert handle_undo_command(store, input_fn=lambda _: "y", output=out) is False
    assert "Nothing to undo" in out.getvalue()

    target = tmp_path / "file.txt"
    target.write_text("original\n", encoding="utf-8")
    store.create_backup(target, tool_name="write_file")
    target.write_text("changed\n", encoding="utf-8")

    # Cancel with [n]
    out.truncate(0)
    out.seek(0)
    assert handle_undo_command(store, input_fn=lambda _: "n", output=out) is False
    assert "[undo] Cancelled." in out.getvalue()
    assert target.read_text(encoding="utf-8") == "changed\n"

    # Cancel via EOFError
    def raise_eof(_: str) -> str:
        raise EOFError

    assert handle_undo_command(store, input_fn=raise_eof, output=out) is False
    assert target.read_text(encoding="utf-8") == "changed\n"

    # Confirm with [y]
    out.truncate(0)
    out.seek(0)
    assert handle_undo_command(store, input_fn=lambda _: "y", output=out) is True
    assert "-changed" in out.getvalue()
    assert "+original" in out.getvalue()
    assert "[undo] Restored file.txt" in out.getvalue()
    assert target.read_text(encoding="utf-8") == "original\n"
    assert store.peek_latest() is None


def test_interactive_chat_edit_then_undo_restores_original(tmp_path: Path) -> None:
    """Done when: Edit then /undo restores the original in interactive chat."""
    guard = WorkspaceGuard(tmp_path)
    backup_store = BackupStore(workspace_root=tmp_path, session_id="chat_undo")
    target = tmp_path / "calc.py"
    original = "def val():\n    return 1\n"
    target.write_text(original, encoding="utf-8")

    registry = ToolRegistry()
    registry.register(EditFileTool(guard=guard, backup_store=backup_store))
    executor = ToolExecutor(
        registry=registry,
        policy=PermissionEngine(mode="ask"),
        guard=guard,
        prompt_fn=lambda _: "y",
    )
    provider = FakeProvider(
        responses=[
            Message(
                role="assistant",
                content="",
                tool_calls=[
                    ToolCall(
                        id="c1",
                        name="edit_file",
                        arguments={
                            "path": "calc.py",
                            "old_text": "return 1",
                            "new_text": "return 42",
                        },
                    )
                ],
            ),
            Message(role="assistant", content="Updated calc.py to return 42."),
        ]
    )
    agent = Agent(
        provider=provider,
        executor=executor,
        config=AgentConfig(),
        workspace_root=tmp_path,
    )

    inputs = iter(["Change return 1 to 42", "/undo", "y", "exit"])
    rc = run_interactive_chat(
        agent=agent,
        new_session=True,
        backup_store=backup_store,
        input_fn=lambda _: next(inputs),
    )

    assert rc == 0
    assert target.read_text(encoding="utf-8") == original
    assert backup_store.peek_latest() is None
