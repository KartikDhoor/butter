"""Security review verification tests for Session 6.10."""

from __future__ import annotations

import os
import stat
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from butter.core import ToolCall
from butter.permissions import PermissionEngine
from butter.tools import (
    BackupStore,
    EditFileTool,
    ToolExecutor,
    WriteFileTool,
    create_default_registry,
)


def test_crash_mid_write_preserves_old_file_and_backup(
    monkeypatch: Any, tmp_path: Path
) -> None:
    """Crash during os.replace leaves the original file intact and keeps a backup."""
    target = tmp_path / "app.py"
    target.write_text("original = 1\n", encoding="utf-8")

    from butter.permissions import WorkspaceGuard

    guard = WorkspaceGuard(root=tmp_path)
    backups = BackupStore(workspace_root=tmp_path)
    reg = create_default_registry(guard=guard)
    reg.register(WriteFileTool(guard=guard, backup_store=backups))
    reg.register(EditFileTool(guard=guard, backup_store=backups))
    executor = ToolExecutor(
        reg, PermissionEngine(mode="ask"), guard, prompt_fn=lambda _a: "y"
    )

    import os

    real_replace = os.replace

    def _crash_replace(src: Any, dst: Any) -> None:
        if Path(dst) == target:
            raise OSError("simulated power loss mid-write")
        real_replace(src, dst)

    monkeypatch.setattr("butter.tools.fs_write.os.replace", _crash_replace)

    res_write = executor.run(
        ToolCall(
            id="w1",
            name="write_file",
            arguments={"path": "app.py", "content": "corrupt = 2\n"},
        )
    )
    assert not res_write.ok
    assert "simulated power loss mid-write" in res_write.output
    assert target.read_text(encoding="utf-8") == "original = 1\n"
    assert [p.name for p in tmp_path.iterdir() if p.name.endswith(".tmp")] == []
    assert len(backups.list_entries()) >= 1

    res_edit = executor.run(
        ToolCall(
            id="e1",
            name="edit_file",
            arguments={"path": "app.py", "old_text": "original = 1", "new_text": "updated = 2"},
        )
    )
    assert not res_edit.ok
    assert target.read_text(encoding="utf-8") == "original = 1\n"
    assert [p.name for p in tmp_path.iterdir() if p.name.endswith(".tmp")] == []


def _make_write_executor(tmp_path: Path) -> tuple[ToolExecutor, BackupStore]:
    from butter.permissions import WorkspaceGuard

    guard = WorkspaceGuard(root=tmp_path)
    backups = BackupStore(workspace_root=tmp_path)
    reg = create_default_registry(guard=guard)
    reg.register(WriteFileTool(guard=guard, backup_store=backups))
    reg.register(EditFileTool(guard=guard, backup_store=backups))
    executor = ToolExecutor(
        reg, PermissionEngine(mode="ask"), guard, prompt_fn=lambda _a: "y"
    )
    return executor, backups


def test_atomic_write_preserves_crlf_and_bom(tmp_path: Path) -> None:
    """write_file and edit_file preserve CRLF line endings and UTF-8 BOM bytes."""
    executor, _ = _make_write_executor(tmp_path)
    target = tmp_path / "win.txt"

    initial = "\ufeffline1\r\nline2\r\n"
    res_write = executor.run(
        ToolCall(
            id="w_crlf",
            name="write_file",
            arguments={"path": "win.txt", "content": initial},
        )
    )
    assert res_write.ok
    raw_after_write = target.read_bytes()
    assert raw_after_write == b"\xef\xbb\xbfline1\r\nline2\r\n"

    res_edit = executor.run(
        ToolCall(
            id="e_crlf",
            name="edit_file",
            arguments={"path": "win.txt", "old_text": "line2", "new_text": "line2_edited"},
        )
    )
    assert res_edit.ok
    raw_after_edit = target.read_bytes()
    assert raw_after_edit == b"\xef\xbb\xbfline1\r\nline2_edited\r\n"


def test_atomic_write_cleans_up_temp_file_on_fsync_failure(
    monkeypatch: Any, tmp_path: Path
) -> None:
    """Failure during fsync removes the temporary file and preserves original."""
    target = tmp_path / "data.txt"
    target.write_bytes(b"keep-me\n")
    executor, _ = _make_write_executor(tmp_path)

    def _fail_fsync(_fd: int) -> None:
        raise OSError("simulated fsync failure")

    monkeypatch.setattr("butter.tools.fs_write.os.fsync", _fail_fsync)

    res = executor.run(
        ToolCall(
            id="w_fsync",
            name="write_file",
            arguments={"path": "data.txt", "content": "new-content\n"},
        )
    )
    assert not res.ok
    assert "simulated fsync failure" in res.output
    assert target.read_bytes() == b"keep-me\n"
    assert [p.name for p in tmp_path.iterdir() if p.name.endswith(".tmp")] == []


@pytest.mark.skipif(sys.platform != "win32", reason="Windows exclusive file lock semantics")
def test_atomic_write_locked_target_on_windows_preserves_file_and_cleans_tmp(
    tmp_path: Path,
) -> None:
    """Locked target on Windows returns ok=False, keeps original, and removes .tmp."""
    target = tmp_path / "locked.txt"
    target.write_bytes(b"locked-original\n")
    executor, _ = _make_write_executor(tmp_path)

    with target.open("rb"):
        res = executor.run(
            ToolCall(
                id="w_locked",
                name="write_file",
                arguments={"path": "locked.txt", "content": "overwrite-attempt\n"},
            )
        )
    assert not res.ok
    assert target.read_bytes() == b"locked-original\n"
    assert [p.name for p in tmp_path.iterdir() if p.name.endswith(".tmp")] == []


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX file mode bits")
def test_atomic_write_preserves_existing_mode_and_uses_umask_for_new_files(
    tmp_path: Path,
) -> None:
    """Existing file mode is preserved and new files honor umask instead of 0o600."""
    executor, _ = _make_write_executor(tmp_path)

    existing = tmp_path / "script.sh"
    existing.write_text("echo 1\n", encoding="utf-8")
    os.chmod(existing, 0o750)

    res_edit = executor.run(
        ToolCall(
            id="e_mode",
            name="edit_file",
            arguments={"path": "script.sh", "old_text": "echo 1", "new_text": "echo 2"},
        )
    )
    assert res_edit.ok
    assert stat.S_IMODE(os.stat(existing).st_mode) == 0o750

    prev_umask = os.umask(0o027)
    try:
        res_new = executor.run(
            ToolCall(
                id="w_mode",
                name="write_file",
                arguments={"path": "new.txt", "content": "hello\n"},
            )
        )
    finally:
        os.umask(prev_umask)
    assert res_new.ok
    assert stat.S_IMODE(os.stat(tmp_path / "new.txt").st_mode) == 0o640


def test_butter_dir_auto_gitignored_keeps_backups_and_logs_untracked(
    tmp_path: Path,
) -> None:
    """Security checklist item 12: .butter/.gitignore keeps backups and logs untracked."""
    from butter.session.audit import AuditLogger

    subprocess.run(["git", "init"], cwd=tmp_path, check=True, capture_output=True)

    target = tmp_path / "tracked.txt"
    target.write_text("hello\n", encoding="utf-8")

    audit = AuditLogger(workspace_root=tmp_path, session_id="sec-item12")
    audit.log_event("test", {"tool": "write_file", "path": "tracked.txt"})
    backups = BackupStore(workspace_root=tmp_path)
    backups.create_backup(target, tool_name="write_file")

    gitignore = tmp_path / ".butter" / ".gitignore"
    assert gitignore.exists()
    assert gitignore.read_text(encoding="utf-8") == "*\n"

    status = subprocess.run(
        ["git", "status", "--porcelain"],
        cwd=tmp_path,
        check=True,
        capture_output=True,
        text=True,
    )
    lines = [line.strip() for line in status.stdout.splitlines() if line.strip()]
    assert lines == ["?? tracked.txt"]


_SQLITE_CONN_MODULES = frozenset(
    {"memory/index.py", "health/ledger.py", "usage/ledger.py"}
)


def test_no_direct_tool_execute_outside_executor() -> None:
    """Every tool.execute() call in src/butter must live in tools/executor.py."""
    src_root = Path(__file__).resolve().parent.parent / "src" / "butter"
    hits: list[str] = []
    for py_file in sorted(src_root.rglob("*.py")):
        rel = py_file.relative_to(src_root).as_posix()
        for lineno, line in enumerate(py_file.read_text(encoding="utf-8").splitlines(), 1):
            if ".execute(" in line:
                if rel in _SQLITE_CONN_MODULES and (
                    "conn.execute(" in line or "connection.execute(" in line
                ):
                    continue
                hits.append(f"{rel}:{lineno}")
    assert len(hits) == 1 and hits[0].startswith("tools/executor.py:")


def test_direct_tool_execute_scan_catches_tool_execute_calls() -> None:
    """Scan rule catches tool.execute() while allowing conn.execute() only in sqlite modules."""
    sample_lines = [
        ("memory/index.py", "conn.execute('SELECT 1')"),
        ("tools/memory.py", "conn.execute('SELECT 1')"),
        ("tools/memory.py", "tool.execute(args)"),
        ("agent/loop.py", "self.execute(call)"),
    ]
    caught = [
        f"{rel}:{line}"
        for rel, line in sample_lines
        if ".execute(" in line
        and not (rel in _SQLITE_CONN_MODULES and "conn.execute(" in line)
    ]
    assert caught == [
        "tools/memory.py:conn.execute('SELECT 1')",
        "tools/memory.py:tool.execute(args)",
        "agent/loop.py:self.execute(call)",
    ]
