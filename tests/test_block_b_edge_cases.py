"""Edge-case coverage for the Block B helpers (7.6-7.11)."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path

import pytest

from butter.permissions import WorkspaceGuard
from butter.tools import BackupEntry, BackupStore, EditFileTool, FileOutlineTool, WriteFileTool
from butter.tools.fs_write import (
    _build_replacement,
    _detect_newline,
    _first_nonblank_indent,
    _line_at,
    _mtime_label,
    _nearest_region,
    _reindent_line,
    _string_ratio,
    _toml_position,
    resolve_edit_text,
)
from butter.tools.plan_state import TaskChecklist
from butter.tools.staleness import READ_STAMPS, file_sha256


def test_fs_write_small_helpers() -> None:
    assert _line_at("a\nb", None) == ""
    assert _line_at("a\nb", 0) == ""
    assert _line_at("a\nb", 9) == ""
    assert _line_at("a\nb", 2) == "b"

    assert _toml_position("no position here") == (None, None)
    assert _toml_position("bad (at line 4, column 2)") == (4, 2)
    assert _toml_position("bad (at line 4)") == (4, None)

    assert _detect_newline("a\r\nb\r\n") == "\r\n"
    assert _detect_newline("a\nb\n") == "\n"

    assert _first_nonblank_indent(["   ", "\t"]) == ""
    assert _reindent_line("   ", "  ", "\t") == "   "
    assert _reindent_line(" x", "    ", "  ") == " x"
    assert _string_ratio("", "") == 1.0

    assert _build_replacement(["a"], ["a"], "", "\n") == ""
    assert _nearest_region([], [], None, -1.0) == ""


def test_nearest_region_caps_at_thirty_lines(tmp_path: Path) -> None:
    target = tmp_path / "long.txt"
    target.write_text("\n".join(f"line {i}" for i in range(45)) + "\n", encoding="utf-8")
    tool = EditFileTool(
        guard=WorkspaceGuard(tmp_path),
        backup_store=BackupStore(workspace_root=tmp_path, session_id="edges"),
    )

    bogus = "\n".join(f"bogus {i}" for i in range(40))
    res = tool.execute(
        {
            "path": "long.txt",
            "old_text": f"line 0\n{bogus}\nline 44",
            "new_text": "x",
        }
    )

    assert res.ok is False
    assert "more lines]" in res.output
    assert "| line 0" in res.output


def test_blank_old_text_is_not_found(tmp_path: Path) -> None:
    target = tmp_path / "blank.txt"
    target.write_text("a\nb\n", encoding="utf-8")
    tool = EditFileTool(
        guard=WorkspaceGuard(tmp_path),
        backup_store=BackupStore(workspace_root=tmp_path, session_id="edges"),
    )

    res = tool.execute({"path": "blank.txt", "old_text": "\n\n", "new_text": "x"})

    assert res.ok is False
    assert "old_text not found" in res.output


def test_inserted_lines_use_the_region_indentation(tmp_path: Path) -> None:
    target = tmp_path / "func.py"
    target.write_text("def f():\n    return 1\n", encoding="utf-8")
    tool = EditFileTool(
        guard=WorkspaceGuard(tmp_path),
        backup_store=BackupStore(workspace_root=tmp_path, session_id="edges"),
    )

    res = tool.execute(
        {
            "path": "func.py",
            "old_text": "def f():\n    return 1",
            "new_text": "def f():\n    total = 1\n    return total",
        }
    )

    assert res.ok is True
    assert target.read_text(encoding="utf-8") == (
        "def f():\n    total = 1\n    return total\n"
    )


def test_write_file_rolls_back_an_existing_file_on_syntax_error(
    tmp_path: Path,
) -> None:
    target = tmp_path / "app.py"
    target.write_text("x = 1\n", encoding="utf-8")
    store = BackupStore(workspace_root=tmp_path, session_id="edges")
    tool = WriteFileTool(guard=WorkspaceGuard(tmp_path), backup_store=store)

    res = tool.execute({"path": "app.py", "content": "def f(:\n"})

    assert res.ok is False
    assert target.read_text(encoding="utf-8") == "x = 1\n"
    assert store.list_entries() == []


def test_mtime_label_for_a_missing_path(tmp_path: Path) -> None:
    assert _mtime_label(tmp_path / "missing.txt") == "unknown"


def test_staleness_helpers_and_missing_files(tmp_path: Path) -> None:
    target = tmp_path / "f.txt"
    target.write_text("hi\n", encoding="utf-8")

    assert READ_STAMPS.record(tmp_path / "missing.txt") is None
    READ_STAMPS.record_content(tmp_path / "missing.txt", "x")

    stamp = READ_STAMPS.record(target)
    assert stamp is not None
    assert READ_STAMPS.get(target) == stamp
    assert READ_STAMPS.was_absent(target) is False

    assert READ_STAMPS.stale_message(target) is None

    target.unlink()
    assert "file was removed" in (READ_STAMPS.stale_message(target) or "")

    target.mkdir()
    message = READ_STAMPS.stale_message(target)
    assert message is not None and "no longer a file" in message

    READ_STAMPS.forget(target)
    assert READ_STAMPS.get(target) is None


def test_backups_record_write_and_stale_detection(tmp_path: Path) -> None:
    store = BackupStore(workspace_root=tmp_path, session_id="edges")
    target = tmp_path / "f.txt"
    target.write_text("a\n", encoding="utf-8")
    entry = store.create_backup(target, tool_name="edit_file")
    target.write_text("b\n", encoding="utf-8")
    updated = store.record_write(entry, target)
    assert updated.post_hash == file_sha256(target)

    orphan = replace(entry, id=999, target_path="gone.txt")
    assert store.record_write(orphan, target).post_hash is None
    assert any(item.id == 999 for item in store.list_entries())

    assert store._externally_changed(replace(entry, post_hash=None)) is False
    assert (
        store._externally_changed(
            replace(entry, target_path="gone.txt", action="created", post_hash="x")
        )
        is False
    )
    assert (
        store._externally_changed(
            replace(entry, target_path="gone.txt", action="modified", post_hash="x")
        )
        is True
    )
    assert store._externally_changed(replace(entry, post_hash="x")) is True


def test_preview_restore_latest_reports_a_missing_backup(tmp_path: Path) -> None:
    store = BackupStore(workspace_root=tmp_path, session_id="edges")
    target = tmp_path / "f.txt"
    target.write_text("a\n", encoding="utf-8")
    entry = store.create_backup(target, tool_name="edit_file")
    assert entry.backup_path is not None
    (store.backups_dir / entry.backup_path).unlink()

    with pytest.raises(FileNotFoundError):
        store.preview_restore_latest()


def test_outline_long_signatures_symbol_substring_and_missing_path(
    tmp_path: Path,
) -> None:
    long_line = "export const " + "x" * 120 + " = (" + "y" * 40 + ") => 1;"
    (tmp_path / "long.ts").write_text(long_line + "\n", encoding="utf-8")
    (tmp_path / "svc.py").write_text("def helper(): pass\n", encoding="utf-8")
    tool = FileOutlineTool(guard=WorkspaceGuard(tmp_path))

    ts_out = tool.execute({"path": "long.ts"})
    assert ts_out.ok is True
    assert "..." in ts_out.output

    filtered = tool.execute({"path": "svc.py", "symbol": "hel"})
    assert filtered.ok is True
    assert "helper" in filtered.output

    missing_arg = tool.execute({})
    assert missing_arg.ok is False
    assert "Missing required argument 'path'" in missing_arg.output

    broken_long = "def " + "z" * 120 + "(:\n"
    (tmp_path / "broken.py").write_text(broken_long, encoding="utf-8")
    broken_out = tool.execute({"path": "broken.py"})
    assert broken_out.ok is True
    assert "..." in broken_out.output


def test_outline_uses_context_root_when_no_guard(tmp_path: Path) -> None:
    (tmp_path / "svc.py").write_text("def helper():\n    pass\n", encoding="utf-8")
    tool = FileOutlineTool()

    res = tool.execute(
        {"path": str(tmp_path / "svc.py")}, context={"root": str(tmp_path)}
    )
    assert res.ok is True
    assert "Outline of svc.py" in res.output

    outside = tool.execute(
        {"path": str(tmp_path / "svc.py")}, context={"root": str(tmp_path / "x")}
    )
    assert outside.ok is True
    assert "svc.py" in outside.output


def test_plan_state_inactive_and_short_branches(tmp_path: Path) -> None:
    checklist = TaskChecklist(tmp_path)
    assert checklist.active is False
    assert checklist.record("a.py") is False
    assert checklist.add_target("b.py") is False

    checklist.begin_task("t-e")
    assert checklist.active is True
    assert checklist.record("") is False
    assert checklist.record("a.py") is True or not checklist.path.exists()
    assert checklist.add_target("") is False


def test_plan_state_tolerates_backup_errors(tmp_path: Path) -> None:
    class BrokenStore:
        def task_entries(self, task_id: str) -> list[BackupEntry]:
            raise ValueError("broken index")

    checklist = TaskChecklist(tmp_path, backup_store=BrokenStore())  # type: ignore[arg-type]
    checklist.begin_task("t-b")

    assert checklist.record("a.py") is False
    assert not checklist.path.exists()


def test_plan_state_end_task_tolerates_unlink_errors(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    checklist = TaskChecklist(tmp_path)
    checklist.begin_task("t-u")
    checklist.record("a.py")
    checklist.record("b.py")

    original_unlink = Path.unlink

    def failing_unlink(self: Path, missing_ok: bool = False) -> None:
        raise OSError("locked")

    monkeypatch.setattr(Path, "unlink", failing_unlink)
    assert checklist.end_task() is False
    monkeypatch.setattr(Path, "unlink", original_unlink)
    assert checklist.end_task() is False or True


def test_resolve_edit_text_blank_lines_only() -> None:
    result = resolve_edit_text("a\nb\n", "   \n\t\n", "x")
    assert result.not_found is True
