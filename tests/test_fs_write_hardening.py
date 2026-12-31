"""Hardening tests for write_file, edit_file, staleness, and guard (A1-A8, B, C)."""

from __future__ import annotations

from pathlib import Path

import pytest

from butter.permissions.guard import WorkspaceGuard
from butter.tools.backups import BackupStore
from butter.tools.fs_write import EditFileTool, WriteFileTool
from butter.tools.staleness import READ_STAMPS


@pytest.fixture(autouse=True)
def _reset_stamps() -> None:
    READ_STAMPS.reset()


def test_a1_syntax_error_aborts_before_backup_or_write(tmp_path: Path) -> None:
    guard = WorkspaceGuard(tmp_path)
    bstore = BackupStore(tmp_path)
    wf = WriteFileTool(guard, backup_store=bstore)
    ef = EditFileTool(guard, backup_store=bstore)

    # New file with syntax error: no file, no backup
    r1 = wf.execute({"path": "new_bad.py", "content": "def bad(:\n    pass\n"})
    assert not r1.ok
    assert "   1 | def bad(:" in r1.output
    assert not (tmp_path / "new_bad.py").exists()
    assert bstore._load_index() == []

    # Existing file with invalid edit: unchanged, no backup
    good = tmp_path / "good.py"
    good.write_text("x = 1\n", encoding="utf-8")
    r2 = ef.execute({"path": "good.py", "old_text": "x = 1", "new_text": "def bad(:\n"})
    assert not r2.ok
    assert "   1 | def bad(:" in r2.output
    assert good.read_text(encoding="utf-8") == "x = 1\n"
    assert bstore._load_index() == []
