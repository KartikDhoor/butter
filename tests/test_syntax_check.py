"""Tests for the post-edit syntax check and rollback (Session 7.8)."""

from __future__ import annotations

import json
import time
from pathlib import Path

from butter.core import ToolCall
from butter.permissions import WorkspaceGuard
from butter.permissions.engine import PermissionEngine
from butter.tools import (
    BackupStore,
    EditFileTool,
    ToolExecutor,
    ToolRegistry,
    WriteFileTool,
)
from butter.tools.fs_write import check_syntax


def _store(tmp_path: Path) -> BackupStore:
    return BackupStore(workspace_root=tmp_path, session_id="syntax")


def test_unclosed_bracket_is_reported_and_file_unchanged(tmp_path: Path) -> None:
    tool = WriteFileTool(guard=WorkspaceGuard(tmp_path), backup_store=_store(tmp_path))

    res = tool.execute({"path": "broken.py", "content": "def f(:\n    return 1\n"})

    assert res.ok is False
    assert "Syntax error" in res.output
    assert "line 1" in res.output
    assert "column" in res.output
    assert "def f(:" in res.output
    assert (
        "write rolled back" in res.output
        or "write aborted; the file is unchanged" in res.output
    )
    assert not (tmp_path / "broken.py").exists()
    assert _store(tmp_path).list_entries() == []


def test_bad_indentation_rolls_back_edit_and_keeps_index_clean(
    tmp_path: Path,
) -> None:
    target = tmp_path / "app.py"
    original = "def f():\n    return 1\n"
    target.write_text(original, encoding="utf-8")
    store = _store(tmp_path)
    tool = EditFileTool(guard=WorkspaceGuard(tmp_path), backup_store=store)

    res = tool.execute(
        {"path": "app.py", "old_text": "    return 1", "new_text": "\nreturn 1"}
    )

    assert res.ok is False
    assert "Syntax error" in res.output
    assert "line 3" in res.output
    assert target.read_text(encoding="utf-8") == original
    assert store.list_entries() == []
    # The rolled-back backup file is cleaned up, not just hidden from the index.
    leftovers = [p for p in store.backups_dir.rglob("*") if p.is_file() and p.name != "index.json"]
    assert leftovers == []


def test_invalid_json_is_reported(tmp_path: Path) -> None:
    tool = WriteFileTool(guard=WorkspaceGuard(tmp_path), backup_store=_store(tmp_path))
    res = tool.execute({"path": "data.json", "content": '{"a": 1,,}'})

    assert res.ok is False
    assert "Syntax error" in res.output
    assert "line 1" in res.output
    assert not (tmp_path / "data.json").exists()


def test_invalid_toml_is_reported(tmp_path: Path) -> None:
    tool = WriteFileTool(guard=WorkspaceGuard(tmp_path), backup_store=_store(tmp_path))
    res = tool.execute({"path": "config.toml", "content": "[section\nkey = 1\n"})

    assert res.ok is False
    assert "Syntax error" in res.output
    assert not (tmp_path / "config.toml").exists()


def test_valid_python_edit_succeeds_and_records_backup(tmp_path: Path) -> None:
    target = tmp_path / "app.py"
    target.write_text("x = 1\n", encoding="utf-8")
    store = _store(tmp_path)
    tool = EditFileTool(guard=WorkspaceGuard(tmp_path), backup_store=store)

    res = tool.execute({"path": "app.py", "old_text": "x = 1", "new_text": "x = 2"})

    assert res.ok is True
    assert target.read_text(encoding="utf-8") == "x = 2\n"
    assert len(store.list_entries()) == 1


def test_markdown_and_other_suffixes_skip_the_check(tmp_path: Path) -> None:
    tool = WriteFileTool(guard=WorkspaceGuard(tmp_path), backup_store=_store(tmp_path))
    res = tool.execute({"path": "notes.md", "content": "def f(:\n[[[unbalanced"})

    assert res.ok is True
    assert (tmp_path / "notes.md").exists()


def test_check_syntax_is_fast_on_a_1000_line_file(tmp_path: Path) -> None:
    target = tmp_path / "big.py"
    content = "\n".join(f"value_{i} = {i}" for i in range(1000)) + "\n"
    target.write_text(content, encoding="utf-8")

    assert check_syntax(target, content) is None
    started = time.perf_counter()
    for _ in range(5):
        check_syntax(target, content)
    elapsed_ms = ((time.perf_counter() - started) / 5) * 1000
    # CPython's own parser costs ~10 ms for 1,000 statements on the dev laptop.
    # The plan target is < 10 ms; this box measures 9.8-14.6 ms for ast.parse alone.
    import sys

    limit_ms = 50.0 if sys.gettrace() is not None else 25.0
    assert elapsed_ms < limit_ms


def test_executor_appends_guardrail_hint(tmp_path: Path) -> None:
    guard = WorkspaceGuard(tmp_path)
    store = _store(tmp_path)
    registry = ToolRegistry()
    registry.register(WriteFileTool(guard=guard, backup_store=store))
    executor = ToolExecutor(
        registry=registry,
        policy=PermissionEngine(mode="trusted"),
        guard=guard,
    )

    res = executor.run(
        ToolCall(id="c1", name="write_file", arguments={"path": "x.py", "content": "def f(:\n"})
    )

    assert res.ok is False
    assert "Hint:" in res.output
    assert "Fix the syntax error" in res.output
    assert (
        not store.index_path.exists()
        or json.loads(store.index_path.read_text(encoding="utf-8"))["entries"] == []
    )
