"""Security review verification tests for Session 6.10."""

from __future__ import annotations

from pathlib import Path
from typing import Any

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


def test_no_direct_tool_execute_outside_executor() -> None:
    """Every tool.execute() call in src/butter must live in tools/executor.py."""
    src_root = Path(__file__).resolve().parent.parent / "src" / "butter"
    hits: list[str] = []
    for py_file in sorted(src_root.rglob("*.py")):
        rel = py_file.relative_to(src_root).as_posix()
        for lineno, line in enumerate(py_file.read_text(encoding="utf-8").splitlines(), 1):
            if ".execute(" in line:
                hits.append(f"{rel}:{lineno}")
    assert hits == ["tools/executor.py:166"]
