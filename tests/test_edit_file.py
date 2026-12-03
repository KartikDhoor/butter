"""Unit and full-pipeline tests for EditFileTool (Session 2.6)."""

from __future__ import annotations

import json
from pathlib import Path

from butter.core import Risk, ToolCall
from butter.permissions import NeedsAsk, PermissionEngine, WorkspaceGuard
from butter.session import AuditLogger
from butter.tools import BackupStore, EditFileTool, ToolExecutor, ToolRegistry


def test_edit_file_metadata(tmp_path: Path) -> None:
    tool = EditFileTool(guard=WorkspaceGuard(tmp_path))
    assert tool.name == "edit_file"
    assert tool.risk == Risk.WRITE
    assert tool.description != ""
    assert tool.description_short != ""
    assert tool.path_parameters == ("path",)
    assert tool.max_output_chars == 4000


def test_edit_file_preview_cases(tmp_path: Path) -> None:
    guard = WorkspaceGuard(tmp_path)
    tool = EditFileTool(guard=guard)
    (tmp_path / "adir").mkdir()

    # Escape / missing / directory / empty old_text
    assert "[invalid path]" in tool.preview(
        {"path": "../x.py", "old_text": "a", "new_text": "b"}
    )
    assert "file not found" in tool.preview(
        {"path": "missing.py", "old_text": "a", "new_text": "b"}
    )
    assert "path is a directory" in tool.preview(
        {"path": "adir", "old_text": "a", "new_text": "b"}
    )

    sample = tmp_path / "sample.py"
    sample.write_text("x = 1\nx = 1\ny = 2\n", encoding="utf-8")

    assert "old_text is empty" in tool.preview(
        {"path": "sample.py", "old_text": "", "new_text": "b"}
    )
    assert "old_text not found" in tool.preview(
        {"path": "sample.py", "old_text": "z = 9", "new_text": "b"}
    )
    assert "matches 2 places (ambiguous)" in tool.preview(
        {"path": "sample.py", "old_text": "x = 1", "new_text": "x = 2"}
    )

    p_diff = tool.preview({"path": "sample.py", "old_text": "y = 2", "new_text": "y = 3"})
    assert "--- a/sample.py" in p_diff
    assert "-y = 2" in p_diff
    assert "+y = 3" in p_diff


def test_edit_file_rejects_ambiguous_not_found_and_invalid_targets_without_modifying(
    tmp_path: Path,
) -> None:
    guard = WorkspaceGuard(tmp_path)
    backup_store = BackupStore(workspace_root=tmp_path, session_id="err_sess")
    tool = EditFileTool(guard=guard, backup_store=backup_store)
    (tmp_path / "adir").mkdir()

    target = tmp_path / "dup.py"
    original = "def a():\n    return 1\n\ndef b():\n    return 1\n"
    target.write_text(original, encoding="utf-8")

    registry = ToolRegistry()
    registry.register(tool)
    executor = ToolExecutor(
        registry=registry,
        policy=PermissionEngine(mode="trusted"),
        guard=guard,
    )

    # Ambiguous old_text -> rejected without modifying file or creating backup
    res_ambig = executor.run(
        "edit_file",
        {"path": "dup.py", "old_text": "    return 1", "new_text": "    return 2"},
    )
    assert res_ambig.ok is False
    assert "matches 2 places" in res_ambig.output
    assert "Hint: Include more surrounding lines" in res_ambig.output
    assert target.read_text(encoding="utf-8") == original
    assert len(backup_store.list_entries()) == 0

    # Not found -> rejected with hint
    res_missing_text = executor.run(
        "edit_file",
        {"path": "dup.py", "old_text": "does_not_exist", "new_text": "x"},
    )
    assert res_missing_text.ok is False
    assert "old_text not found" in res_missing_text.output
    assert "Hint: Re-read the file" in res_missing_text.output

    # Empty old_text -> rejected with hint
    res_empty = executor.run(
        "edit_file",
        {"path": "dup.py", "old_text": "", "new_text": "x"},
    )
    assert res_empty.ok is False
    assert "old_text must be non-empty" in res_empty.output
    assert "Hint: Provide the exact non-empty text snippet" in res_empty.output

    # Missing file & directory
    res_no_file = executor.run(
        "edit_file",
        {"path": "nope.py", "old_text": "a", "new_text": "b"},
    )
    assert res_no_file.ok is False
    assert "File not found" in res_no_file.output

    res_dir = executor.run(
        "edit_file",
        {"path": "adir", "old_text": "a", "new_text": "b"},
    )
    assert res_dir.ok is False
    assert "Path is a directory" in res_dir.output
    assert len(backup_store.list_entries()) == 0


def test_edit_file_full_pipeline_creates_restorable_backup_and_audit_log(
    tmp_path: Path,
) -> None:
    """Pipeline test: repair aliases -> confine -> permission diff -> execute -> backup -> audit."""
    guard = WorkspaceGuard(tmp_path)
    backup_store = BackupStore(workspace_root=tmp_path, session_id="edit_pipe")
    audit_logger = AuditLogger(workspace_root=tmp_path, session_id="edit_pipe")
    tool = EditFileTool(guard=guard, backup_store=backup_store)

    registry = ToolRegistry()
    registry.register(tool)
    engine = PermissionEngine(mode="ask")

    target = tmp_path / "pkg" / "calc.py"
    target.parent.mkdir(parents=True)
    original = "def add(a, b):\n    return a + b\n"
    target.write_text(original, encoding="utf-8")

    seen_prompts: list[NeedsAsk] = []
    executor = ToolExecutor(
        registry=registry,
        policy=engine,
        guard=guard,
        prompt_fn=lambda ask: (seen_prompts.append(ask) or "y"),  # type: ignore[func-returns-value]
        audit_logger=audit_logger,
    )

    # Alias keys + leading indentation preserved by repair layer
    res = executor.run(
        ToolCall(
            id="c1",
            name="edit_file",
            arguments={
                "filepath": "pkg/calc.py",
                "old": "    return a + b",
                "replace": "    return a + b + 0",
            },
        )
    )
    assert res.ok is True
    assert res.changed_files == ["pkg/calc.py"]
    assert len(seen_prompts) == 1
    assert "-    return a + b" in seen_prompts[0].preview
    assert "+    return a + b + 0" in seen_prompts[0].preview
    assert target.read_text(encoding="utf-8") == "def add(a, b):\n    return a + b + 0\n"

    # Backup entry persisted in index.json and restorable
    raw_index = json.loads(backup_store.index_path.read_text(encoding="utf-8"))
    assert len(raw_index["entries"]) == 1
    assert raw_index["entries"][0]["tool_name"] == "edit_file"
    assert '"tool": "edit_file"' in audit_logger.jsonl_path.read_text(encoding="utf-8")

    restored = backup_store.restore_latest()
    assert restored is not None
    assert target.read_text(encoding="utf-8") == original
