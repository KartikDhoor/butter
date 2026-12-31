"""Tests for Part 12 BaselineStore, run_command snapshots, GC, and per-hunk review."""

from __future__ import annotations

import os
import time
from pathlib import Path

from butter.tools.baselines import BaselineStore, compute_hunks


def test_baseline_create_and_reject_removes_empty_dirs(tmp_path: Path) -> None:
    store = BaselineStore(tmp_path, session_id="s1")
    target = tmp_path / "pkg" / "sub" / "hello.py"
    store.capture_before("pkg/sub/hello.py", message_id="m1")
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text("print('hi')\n", encoding="utf-8")
    store.record_after("pkg/sub/hello.py", message_id="m1")

    assert len(store.list_pending()) == 1
    res = store.reject_file("pkg/sub/hello.py")
    assert res["ok"] is True
    assert not target.exists()
    assert not (tmp_path / "pkg" / "sub").exists()
    assert not (tmp_path / "pkg").exists()


def test_baseline_manual_edit_conflict_and_force_reject(tmp_path: Path) -> None:
    f = tmp_path / "app.py"
    f.write_text("x = 1\n", encoding="utf-8")
    store = BaselineStore(tmp_path, session_id="s2")
    store.capture_before("app.py", message_id="m1")
    f.write_text("x = 2\n", encoding="utf-8")
    store.record_after("app.py", message_id="m1")

    # User edits file manually while pending
    f.write_text("x = 99\n", encoding="utf-8")
    res = store.reject_file("app.py")
    assert res["ok"] is False
    assert res["conflict"] is True
    assert f.read_text(encoding="utf-8") == "x = 99\n"

    # Force reject restores baseline
    res2 = store.reject_file("app.py", force=True)
    assert res2["ok"] is True
    assert f.read_text(encoding="utf-8") == "x = 1\n"


def test_run_command_snapshot_tracks_created_and_modified(tmp_path: Path) -> None:
    existing = tmp_path / "a.txt"
    existing.write_text("before\n", encoding="utf-8")
    store = BaselineStore(tmp_path, session_id="s3")
    snap, truncated = store.snapshot_workspace()
    assert truncated is False

    existing.write_text("after\n", encoding="utf-8")
    (tmp_path / "gen.txt").write_text("generated\n", encoding="utf-8")
    changed = store.record_command_diff(snap, message_id="m_cmd")
    assert sorted(changed) == ["a.txt", "gen.txt"]
    assert len(store.list_pending()) == 2


def test_gc_never_deletes_pending_baselines(tmp_path: Path) -> None:
    store = BaselineStore(tmp_path, session_id="old_pending", max_age_days=1, max_disk_mb=1)
    f = tmp_path / "keep.py"
    f.write_text("a = 1\n", encoding="utf-8")
    store.capture_before("keep.py", message_id="m1")
    f.write_text("a = 2\n", encoding="utf-8")
    store.record_after("keep.py", message_id="m1")

    # Make manifest look 30 days old
    old_ts = time.time() - (30 * 86400)
    os.utime(store.manifest_path, (old_ts, old_ts))
    store.gc_resolved()
    # Pending baseline must still exist
    assert store.manifest_path.is_file()
    assert len(store.list_pending()) == 1


def _three_hunk_setup(tmp_path: Path) -> tuple[BaselineStore, Path]:
    f = tmp_path / "multi.py"
    old_lines = [f"line_{i}\n" for i in range(1, 22)]
    f.write_text("".join(old_lines), encoding="utf-8")
    store = BaselineStore(tmp_path, session_id="hunk_test")
    store.capture_before("multi.py", message_id="m1")
    new_lines = list(old_lines)
    new_lines[1] = "line_2_CHANGED\n"
    new_lines[10] = "line_11_CHANGED\n"
    new_lines[19] = "line_20_CHANGED\n"
    f.write_text("".join(new_lines), encoding="utf-8")
    store.record_after("multi.py", message_id="m1")
    return store, f


def test_hunk_reject_first_of_three(tmp_path: Path) -> None:
    store, f = _three_hunk_setup(tmp_path)
    hunks = store.list_hunks("multi.py")
    assert len(hunks) == 3
    res = store.reject_hunk("multi.py", hunks[0]["hunk_id"])
    assert res["ok"] is True
    assert len(res["remaining_hunks"]) == 2
    txt = f.read_text(encoding="utf-8")
    assert "line_2\n" in txt
    assert "line_11_CHANGED\n" in txt
    assert "line_20_CHANGED\n" in txt


def test_hunk_accept_middle_of_three(tmp_path: Path) -> None:
    store, f = _three_hunk_setup(tmp_path)
    hunks = store.list_hunks("multi.py")
    assert len(hunks) == 3
    res = store.accept_hunk("multi.py", hunks[1]["hunk_id"])
    assert res["ok"] is True
    assert len(res["remaining_hunks"]) == 2
    # Working file keeps all changes; baseline now has line_11_CHANGED
    assert "line_11_CHANGED\n" in f.read_text(encoding="utf-8")
    rem_lines = ["".join(h["new_lines"]) for h in res["remaining_hunks"]]
    assert "line_11_CHANGED\n" not in rem_lines


def test_hunk_reject_last_after_nearby_user_edit(tmp_path: Path) -> None:
    store, f = _three_hunk_setup(tmp_path)
    hunks = store.list_hunks("multi.py")
    assert len(hunks) == 3
    # User edits an unrelated nearby line (line 17)
    lines = f.read_text(encoding="utf-8").splitlines(keepends=True)
    lines[16] = "line_17_USER_EDIT\n"
    f.write_text("".join(lines), encoding="utf-8")

    # Last hunk should still anchor or cleanly revert line_20_CHANGED without losing user edit
    res = store.reject_hunk("multi.py", hunks[2]["hunk_id"])
    assert res["ok"] is True
    final_txt = f.read_text(encoding="utf-8")
    assert "line_17_USER_EDIT\n" in final_txt
    assert "line_20\n" in final_txt
    assert len(compute_hunks("a\n", "b\n")) == 1


def test_edit_file_empty_old_text_populates_and_appends(tmp_path: Path) -> None:
    from butter.permissions import WorkspaceGuard
    from butter.tools.fs_write import EditFileTool

    target = tmp_path / "ops.py"
    target.write_text("", encoding="utf-8")
    tool = EditFileTool(guard=WorkspaceGuard(tmp_path))

    res1 = tool.execute({"path": "ops.py", "old_text": "", "new_text": "def a():\n    return 1\n"})
    assert res1.ok is True
    assert "def a():" in target.read_text(encoding="utf-8")

    res2 = tool.execute({"path": "ops.py", "old_text": "", "new_text": "def b():\n    return 2\n"})
    assert res2.ok is True
    txt = target.read_text(encoding="utf-8")
    assert "def a():" in txt and "def b():" in txt


def test_path_guard_normalizes_slashes_and_drive_case(tmp_path: Path) -> None:
    import pytest

    from butter.permissions import PathEscape, WorkspaceGuard

    guard = WorkspaceGuard(tmp_path)
    abs_fwd = (tmp_path / "sub" / "file.py").as_posix()
    if len(abs_fwd) > 2 and abs_fwd[1] == ":":
        abs_fwd = abs_fwd[0].swapcase() + abs_fwd[1:]
    resolved = guard.resolve_inside(abs_fwd)
    assert resolved == (tmp_path / "sub" / "file.py").resolve()

    with pytest.raises(PathEscape, match="relative to the workspace root"):
        guard.resolve_inside(tmp_path.parent / "outside.txt")
