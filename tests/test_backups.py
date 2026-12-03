"""Unit tests for BackupStore and persistent backup index (Session 2.4)."""

from __future__ import annotations

import json
import os
import time
from pathlib import Path

import pytest

from butter.permissions.guard import PathEscape
from butter.tools import BackupEntry, BackupStore


def test_backup_store_creates_gitignore_and_pre_write_copy(tmp_path: Path) -> None:
    src_dir = tmp_path / "src"
    src_dir.mkdir()
    target = src_dir / "app.py"
    target.write_text("v1 = True\n", encoding="utf-8")

    store = BackupStore(workspace_root=tmp_path, session_id="sess_1")
    gitignore = tmp_path / ".butter" / ".gitignore"
    assert gitignore.exists()
    assert gitignore.read_text(encoding="utf-8").strip() == "*"

    entry = store.create_backup("src/app.py", tool_name="write_file")
    assert entry.id == 1
    assert entry.session_id == "sess_1"
    assert entry.target_path == "src/app.py"
    assert entry.existed is True
    assert entry.backup_path == "sess_1/1-src/app.py"

    copied = store.backups_dir / entry.backup_path
    assert copied.exists()
    assert copied.read_text(encoding="utf-8") == "v1 = True\n"

    # Verify index.json persisted
    raw_index = json.loads(store.index_path.read_text(encoding="utf-8"))
    assert len(raw_index["entries"]) == 1
    assert BackupEntry.from_dict(raw_index["entries"][0]) == entry


def test_backup_and_restore_overwritten_and_new_files(tmp_path: Path) -> None:
    existing = tmp_path / "notes.txt"
    existing.write_text("original content\n", encoding="utf-8")
    new_file = tmp_path / "new_mod.py"

    store = BackupStore(workspace_root=tmp_path, session_id="sess_2")

    # Backup before overwriting existing file
    e1 = store.create_backup(existing, tool_name="edit_file")
    assert e1.existed is True
    existing.write_text("modified content\n", encoding="utf-8")

    # Backup before creating new file
    e2 = store.create_backup(new_file, tool_name="write_file")
    assert e2.existed is False
    assert e2.backup_path is None
    new_file.write_text("created\n", encoding="utf-8")

    assert len(store.list_entries()) == 2
    assert store.peek_latest() == e2

    # Undo e2 -> removes newly created file
    popped2 = store.restore_latest()
    assert popped2 == e2
    assert not new_file.exists()

    # Undo e1 -> restores original content
    popped1 = store.restore_latest()
    assert popped1 == e1
    assert existing.read_text(encoding="utf-8") == "original content\n"

    # Empty stack
    assert store.peek_latest() is None
    assert store.restore_latest() is None


def test_backup_rejects_outside_workspace(tmp_path: Path) -> None:
    ws = tmp_path / "ws"
    ws.mkdir()
    outside = tmp_path / "secret.txt"
    outside.write_text("nope", encoding="utf-8")

    store = BackupStore(workspace_root=ws, session_id="sess_escape")
    with pytest.raises(PathEscape):
        store.create_backup(outside)


def test_restore_raises_when_backup_file_missing(tmp_path: Path) -> None:
    target = tmp_path / "data.txt"
    target.write_text("hello", encoding="utf-8")
    store = BackupStore(workspace_root=tmp_path, session_id="sess_missing")
    entry = store.create_backup(target)
    assert entry.backup_path is not None

    (store.backups_dir / entry.backup_path).unlink()
    with pytest.raises(FileNotFoundError, match="Backup file missing"):
        store.restore_latest()


def test_prune_old_backups_preserves_referenced_and_removes_stale(tmp_path: Path) -> None:
    f1 = tmp_path / "a.txt"
    f1.write_text("a", encoding="utf-8")
    store = BackupStore(workspace_root=tmp_path, session_id="sess_active")
    active_entry = store.create_backup(f1)
    assert active_entry.backup_path is not None

    # Create an old unreferenced backup file in an old session folder
    old_dir = store.backups_dir / "sess_old"
    old_dir.mkdir(parents=True)
    stale = old_dir / "99-stale.txt"
    stale.write_text("old", encoding="utf-8")

    old_mtime = time.time() - (20 * 86400)
    os.utime(stale, (old_mtime, old_mtime))
    active_file = store.backups_dir / active_entry.backup_path
    os.utime(active_file, (old_mtime, old_mtime))

    removed = store.prune_old_backups(max_age_days=14)
    assert removed == 1
    assert not stale.exists()
    assert not old_dir.exists()
    assert active_file.exists()
    assert store.prune_old_backups(max_age_days=-1) == 0
