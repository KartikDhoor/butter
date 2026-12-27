"""Tests for task-scoped undo (Session 7.11)."""

from __future__ import annotations

import io
import json
from pathlib import Path

import pytest

from butter.cli import handle_undo_task_command
from butter.permissions import WorkspaceGuard
from butter.tools import BackupStore, EditFileTool, WriteFileTool


@pytest.fixture()
def workspace(tmp_path: Path) -> tuple[Path, BackupStore, EditFileTool, WriteFileTool]:
    store = BackupStore(workspace_root=tmp_path, session_id="undo_task")
    editor = EditFileTool(guard=WorkspaceGuard(tmp_path), backup_store=store)
    writer = WriteFileTool(guard=WorkspaceGuard(tmp_path), backup_store=store)
    return tmp_path, store, editor, writer


def _seed_task(
    root: Path, store: BackupStore, editor: EditFileTool, writer: WriteFileTool
) -> None:
    for name in ("a.txt", "b.txt", "c.txt"):
        (root / name).write_text(f"original {name}\n", encoding="utf-8")
    store.begin_task("t-1")
    for name in ("a.txt", "b.txt", "c.txt"):
        res = editor.execute(
            {
                "path": name,
                "old_text": f"original {name}",
                "new_text": f"changed {name}",
            }
        )
        assert res.ok is True
    created = writer.execute({"path": "d.txt", "content": "new file\n"})
    assert created.ok is True
    store.end_task()


def test_task_undo_reverts_three_files_and_deletes_created_file(
    workspace: tuple[Path, BackupStore, EditFileTool, WriteFileTool],
) -> None:
    root, store, editor, writer = workspace
    _seed_task(root, store, editor, writer)

    entries = store.task_entries("t-1")
    assert len(entries) == 4
    assert [entry.action for entry in entries] == [
        "modified",
        "modified",
        "modified",
        "created",
    ]
    assert all(entry.post_hash for entry in entries)

    restored, skipped = store.restore_task("t-1")

    assert skipped == []
    assert len(restored) == 4
    for name in ("a.txt", "b.txt", "c.txt"):
        assert (root / name).read_text(encoding="utf-8") == f"original {name}\n"
    assert not (root / "d.txt").exists()
    assert store.list_entries() == []


def test_preview_shows_a_combined_diff_and_delete_line(
    workspace: tuple[Path, BackupStore, EditFileTool, WriteFileTool],
) -> None:
    root, store, editor, writer = workspace
    _seed_task(root, store, editor, writer)

    preview = store.preview_restore_task("t-1")

    assert preview is not None
    diff_text, skipped = preview
    assert skipped == []
    assert "-changed a.txt" in diff_text
    assert "+original a.txt" in diff_text
    assert "delete newly created file" in diff_text.lower()
    # Preview must not change anything.
    assert (root / "a.txt").read_text(encoding="utf-8") == "changed a.txt\n"


def test_externally_changed_file_is_skipped_with_a_warning(
    workspace: tuple[Path, BackupStore, EditFileTool, WriteFileTool],
) -> None:
    root, store, editor, writer = workspace
    _seed_task(root, store, editor, writer)
    (root / "b.txt").write_text("manual edit after task\n", encoding="utf-8")

    preview = store.preview_restore_task("t-1")
    assert preview is not None
    _, skipped_preview = preview
    assert skipped_preview == ["b.txt"]

    restored, skipped = store.restore_task("t-1")

    assert skipped == ["b.txt"]
    assert len(restored) == 3
    assert (root / "b.txt").read_text(encoding="utf-8") == "manual edit after task\n"
    assert (root / "a.txt").read_text(encoding="utf-8") == "original a.txt\n"
    assert not (root / "d.txt").exists()
    # The skipped entry stays in the index for a later retry.
    remaining = store.task_entries("t-1")
    assert [entry.target_path for entry in remaining] == ["b.txt"]


def test_handle_undo_task_command_reports_nothing_to_undo(
    workspace: tuple[Path, BackupStore, EditFileTool, WriteFileTool],
) -> None:
    _, store, _, _ = workspace
    out = io.StringIO()

    assert handle_undo_task_command(store, input_fn=lambda _: "y", output=out) is False
    assert "Nothing to undo for this task." in out.getvalue()

    assert (
        handle_undo_task_command(store, task_id="t-missing", input_fn=lambda _: "y", output=out)
        is False
    )
    assert out.getvalue().count("Nothing to undo for this task.") == 2


def test_handle_undo_task_command_confirm_and_cancel(
    workspace: tuple[Path, BackupStore, EditFileTool, WriteFileTool],
) -> None:
    root, store, editor, writer = workspace
    _seed_task(root, store, editor, writer)
    out = io.StringIO()

    cancelled = handle_undo_task_command(
        store, task_id="t-1", input_fn=lambda _: "n", output=out
    )
    assert cancelled is False
    assert "[undo] Cancelled." in out.getvalue()
    assert (root / "a.txt").read_text(encoding="utf-8") == "changed a.txt\n"

    out = io.StringIO()
    confirmed = handle_undo_task_command(
        store, input_fn=lambda _: "y", output=out
    )
    assert confirmed is True
    assert "Reverted 4 file(s) for task t-1." in out.getvalue()
    assert (root / "a.txt").read_text(encoding="utf-8") == "original a.txt\n"
    assert not (root / "d.txt").exists()


def test_handle_undo_task_command_warns_about_skipped_files(
    workspace: tuple[Path, BackupStore, EditFileTool, WriteFileTool],
) -> None:
    root, store, editor, writer = workspace
    _seed_task(root, store, editor, writer)
    (root / "c.txt").write_text("manual\n", encoding="utf-8")
    out = io.StringIO()

    handle_undo_task_command(store, task_id="t-1", input_fn=lambda _: "y", output=out)

    text = out.getvalue()
    assert "will be skipped: c.txt" in text
    assert "Skipped (changed on disk): c.txt" in text


def test_two_edits_of_one_file_restore_the_original(
    workspace: tuple[Path, BackupStore, EditFileTool, WriteFileTool],
) -> None:
    root, store, editor, _ = workspace
    (root / "x.txt").write_text("x = 1\n", encoding="utf-8")
    store.begin_task("t-2")
    editor.execute({"path": "x.txt", "old_text": "x = 1", "new_text": "x = 2"})
    editor.execute({"path": "x.txt", "old_text": "x = 2", "new_text": "x = 3"})
    store.end_task()
    assert (root / "x.txt").read_text(encoding="utf-8") == "x = 3\n"

    store.restore_task("t-2")

    assert (root / "x.txt").read_text(encoding="utf-8") == "x = 1\n"
    assert store.list_entries() == []


def test_crash_mid_undo_is_resumable(
    workspace: tuple[Path, BackupStore, EditFileTool, WriteFileTool],
) -> None:
    root, store, editor, writer = workspace
    _seed_task(root, store, editor, writer)
    original_restore = store._restore_entry
    calls = {"n": 0}

    def flaky(entry: object) -> None:
        calls["n"] += 1
        if calls["n"] == 2:
            raise OSError("simulated crash mid-undo")
        original_restore(entry)  # type: ignore[arg-type]

    store._restore_entry = flaky  # type: ignore[method-assign]
    with pytest.raises(OSError):
        store.restore_task("t-1")

    remaining = store.task_entries("t-1")
    assert len(remaining) == 3
    assert [entry.target_path for entry in remaining] == ["a.txt", "b.txt", "c.txt"]

    store._restore_entry = original_restore  # type: ignore[method-assign]
    restored, _ = store.restore_task("t-1")

    assert len(restored) == 3
    assert store.list_entries() == []
    assert (root / "a.txt").read_text(encoding="utf-8") == "original a.txt\n"
    assert not (root / "d.txt").exists()


def test_legacy_index_entries_load_without_task_fields(tmp_path: Path) -> None:
    store = BackupStore(workspace_root=tmp_path, session_id="legacy")
    payload = {
        "version": 1,
        "entries": [
            {
                "id": 1,
                "session_id": "legacy",
                "target_path": "old.txt",
                "backup_path": None,
                "existed": False,
                "created_at": "2026-12-01T00:00:00+00:00",
                "tool_name": "write_file",
            }
        ],
    }
    store.index_path.write_text(json.dumps(payload), encoding="utf-8")

    entry = store.list_entries()[0]

    assert entry.task_id is None
    assert entry.action == "created"
    assert entry.post_hash is None
    assert store.task_entries("anything") == []
