"""Unit and full-pipeline tests for WriteFileTool (Session 2.5)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from butter.core import Risk, ToolCall
from butter.permissions import NeedsAsk, PermissionEngine, WorkspaceGuard
from butter.session import AuditLogger
from butter.tools import BackupStore, ToolExecutor, ToolRegistry, WriteFileTool


def test_write_file_metadata_and_schema(tmp_path: Path) -> None:
    guard = WorkspaceGuard(tmp_path)
    tool = WriteFileTool(guard=guard)
    assert tool.name == "write_file"
    assert tool.risk == Risk.WRITE
    assert tool.description != ""
    assert tool.description_short != ""
    assert tool.path_parameters == ("path",)
    assert tool.max_output_chars == 4000
    assert tool.max_content_bytes == 200 * 1024


def test_write_file_preview_diff_and_new_file(tmp_path: Path) -> None:
    guard = WorkspaceGuard(tmp_path)
    tool = WriteFileTool(guard=guard)

    # New file <= 40 lines
    p_new = tool.preview({"path": "hello.py", "content": "print('hi')\n"})
    assert "New file hello.py" in p_new
    assert "print('hi')" in p_new

    # New file > 40 lines
    long_content = "".join(f"line {i}\n" for i in range(50))
    p_long = tool.preview({"path": "long.txt", "content": long_content})
    assert "first 40 lines" in p_long
    assert "10 more lines" in p_long

    # Existing file -> unified diff
    target = tmp_path / "app.py"
    target.write_text("x = 1\ny = 2\n", encoding="utf-8")
    p_diff = tool.preview({"path": "app.py", "content": "x = 1\ny = 99\n"})
    assert "--- a/app.py" in p_diff
    assert "+++ b/app.py" in p_diff
    assert "-y = 2" in p_diff
    assert "+y = 99" in p_diff

    # Identical content
    assert "no content changes" in tool.preview({"path": "app.py", "content": "x = 1\ny = 2\n"})

    # Large diff (> 60 lines)
    huge_old = "".join(f"old {i}\n" for i in range(80))
    huge_new = "".join(f"new {i}\n" for i in range(80))
    (tmp_path / "huge.txt").write_text(huge_old, encoding="utf-8")
    p_huge = tool.preview({"path": "huge.txt", "content": huge_new})
    assert "more diff lines" in p_huge

    # Escape path
    assert "[invalid path]" in tool.preview({"path": "../outside.py", "content": "x"})


def test_write_file_full_pipeline_creates_restorable_backup_and_audit_log(
    tmp_path: Path,
) -> None:
    """Pipeline test: validate/repair -> confine -> permission (with diff) -> execute -> audit."""
    guard = WorkspaceGuard(tmp_path)
    backup_store = BackupStore(workspace_root=tmp_path, session_id="pipe_sess")
    audit_logger = AuditLogger(workspace_root=tmp_path, session_id="pipe_sess")
    tool = WriteFileTool(guard=guard, backup_store=backup_store)

    registry = ToolRegistry()
    registry.register(tool)
    engine = PermissionEngine(mode="ask")

    target = tmp_path / "sub" / "mod.py"
    target.parent.mkdir(parents=True)
    target.write_text("VALUE = 1\n", encoding="utf-8")

    seen_prompts: list[NeedsAsk] = []
    decision_iter = iter(["n", "y"])

    def prompt_fn(ask: NeedsAsk) -> Any:
        seen_prompts.append(ask)
        return next(decision_iter)

    executor = ToolExecutor(
        registry=registry,
        policy=engine,
        guard=guard,
        prompt_fn=prompt_fn,
        audit_logger=audit_logger,
    )

    # 1. Confinement blocks escape BEFORE permission prompt
    escape_res = executor.run(
        ToolCall(id="c0", name="write_file", arguments={"path": "../escape.py", "content": "bad"})
    )
    assert escape_res.ok is False
    assert "Path confinement escape blocked" in escape_res.output
    assert len(seen_prompts) == 0

    # 2. Denial [n] leaves original untouched and creates no backup
    deny_res = executor.run(
        ToolCall(
            id="c1",
            name="write_file",
            arguments={"filepath": "sub/mod.py", "new_content": "VALUE = 2\n"},
        )
    )
    assert deny_res.ok is False
    assert len(seen_prompts) == 1
    assert "--- a/sub/mod.py" in seen_prompts[0].preview
    assert "+VALUE = 2" in seen_prompts[0].preview
    assert target.read_text(encoding="utf-8") == "VALUE = 1\n"
    assert len(backup_store.list_entries()) == 0

    # 3. Approval [y] with alias keys writes file, creates BackupStore entry, and logs to disk
    ok_res = executor.run(
        ToolCall(
            id="c2",
            name="write_file",
            arguments={"filepath": "sub/mod.py", "new_content": "VALUE = 2\n"},
        )
    )
    assert ok_res.ok is True
    assert ok_res.changed_files == ["sub/mod.py"]
    assert target.read_text(encoding="utf-8") == "VALUE = 2\n"

    # Verify index.json on disk has restorable backup entry
    raw_index = json.loads(backup_store.index_path.read_text(encoding="utf-8"))
    assert len(raw_index["entries"]) == 1
    assert raw_index["entries"][0]["target_path"] == "sub/mod.py"

    # Verify audit log recorded executed write_file
    jsonl_text = audit_logger.jsonl_path.read_text(encoding="utf-8")
    assert '"tool": "write_file"' in jsonl_text

    # Restore via BackupStore and verify original state returns
    restored = backup_store.restore_latest()
    assert restored is not None
    assert target.read_text(encoding="utf-8") == "VALUE = 1\n"


def test_write_file_errors_directory_and_content_too_large(tmp_path: Path) -> None:
    guard = WorkspaceGuard(tmp_path)
    (tmp_path / "adir").mkdir()
    tool = WriteFileTool(guard=guard)

    registry = ToolRegistry()
    registry.register(tool)
    executor = ToolExecutor(
        registry=registry,
        policy=PermissionEngine(mode="trusted"),
        guard=guard,
    )

    res_dir = executor.run("write_file", {"path": "adir", "content": "hi"})
    assert res_dir.ok is False
    assert "Path is a directory" in res_dir.output

    oversized = "A" * (200 * 1024 + 10)
    res_big = executor.run("write_file", {"path": "big.txt", "content": oversized})
    assert res_big.ok is False
    assert "Content too large" in res_big.output
    assert "Hint: Reduce content size under 200 KB" in res_big.output
