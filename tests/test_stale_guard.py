"""Tests for the mandatory stale-file guard (Session 7.9)."""

from __future__ import annotations

import os
import statistics
import time
from pathlib import Path

from butter.agent import Agent
from butter.cli import build_agent
from butter.core import ToolCall
from butter.permissions import WorkspaceGuard
from butter.providers import FakeProvider
from butter.tools import BackupStore, EditFileTool, ReadFileTool, WriteFileTool
from butter.tools.staleness import file_sha256


def _edit(tmp_path: Path) -> EditFileTool:
    return EditFileTool(
        guard=WorkspaceGuard(tmp_path),
        backup_store=BackupStore(workspace_root=tmp_path, session_id="stale"),
    )


def test_external_edit_is_refused_until_the_file_is_read_again(tmp_path: Path) -> None:
    target = tmp_path / "app.py"
    target.write_text("x = 1\n", encoding="utf-8")
    reader = ReadFileTool(guard=WorkspaceGuard(tmp_path))
    editor = _edit(tmp_path)

    assert reader.execute({"path": "app.py"}).ok is True
    target.write_text("x = 2\n", encoding="utf-8")

    refused = editor.execute(
        {"path": "app.py", "old_text": "x = 2", "new_text": "x = 3"}
    )
    assert refused.ok is False
    assert "file changed on disk since last read" in refused.output
    assert "read " in refused.output and "modified " in refused.output
    assert "Call read_file before editing." in refused.output
    assert target.read_text(encoding="utf-8") == "x = 2\n"

    assert reader.execute({"path": "app.py"}).ok is True
    applied = editor.execute(
        {"path": "app.py", "old_text": "x = 2", "new_text": "x = 3"}
    )
    assert applied.ok is True
    assert target.read_text(encoding="utf-8") == "x = 3\n"


def test_write_file_refuses_a_file_changed_since_the_read(tmp_path: Path) -> None:
    target = tmp_path / "notes.txt"
    target.write_text("one\n", encoding="utf-8")
    reader = ReadFileTool(guard=WorkspaceGuard(tmp_path))
    writer = WriteFileTool(
        guard=WorkspaceGuard(tmp_path),
        backup_store=BackupStore(workspace_root=tmp_path, session_id="stale"),
    )

    assert reader.execute({"path": "notes.txt"}).ok is True
    target.write_text("manual edit\n", encoding="utf-8")

    res = writer.execute({"path": "notes.txt", "content": "from model\n"})

    assert res.ok is False
    assert "file changed on disk since last read" in res.output
    assert target.read_text(encoding="utf-8") == "manual edit\n"


def test_file_created_externally_after_preview_is_not_clobbered(tmp_path: Path) -> None:
    writer = WriteFileTool(
        guard=WorkspaceGuard(tmp_path),
        backup_store=BackupStore(workspace_root=tmp_path, session_id="stale"),
    )

    preview = writer.preview({"path": "new.txt", "content": "model content\n"})
    assert "New file new.txt" in preview

    (tmp_path / "new.txt").write_text("user content\n", encoding="utf-8")
    res = writer.execute({"path": "new.txt", "content": "model content\n"})

    assert res.ok is False
    assert "would clobber" in res.output
    assert (tmp_path / "new.txt").read_text(encoding="utf-8") == "user content\n"


def test_touch_without_content_change_does_not_block(tmp_path: Path) -> None:
    target = tmp_path / "app.py"
    target.write_text("x = 1\n", encoding="utf-8")
    ReadFileTool(guard=WorkspaceGuard(tmp_path)).execute({"path": "app.py"})

    future = time.time() + 120
    os.utime(target, (future, future))

    res = _edit(tmp_path).execute(
        {"path": "app.py", "old_text": "x = 1", "new_text": "x = 2"}
    )
    assert res.ok is True


def test_agent_drops_duplicate_read_cache_for_a_stale_file(tmp_path: Path) -> None:
    agent: Agent = build_agent(
        workspace_path=tmp_path,
        provider=FakeProvider(responses=["ok"]),
    )
    target = tmp_path / "app.py"
    target.write_text("x = 1\n", encoding="utf-8")
    key = (target.as_posix(), None, None)
    agent._read_cache[key] = (0, 0)
    agent._read_cache[((tmp_path / "other.py").as_posix(), None, None)] = (0, 0)

    agent._invalidate_read_cache(
        ToolCall(id="c1", name="edit_file", arguments={"path": "app.py"})
    )

    assert key not in agent._read_cache
    assert all(item[0] != target.as_posix() for item in agent._read_cache)
    assert len(agent._read_cache) == 1
    agent.mcp_manager.close()


def test_hash_of_a_1000_line_file_is_under_2ms(tmp_path: Path) -> None:
    target = tmp_path / "big.py"
    target.write_text(
        "\n".join(f"value_{i} = {i}" for i in range(1000)) + "\n", encoding="utf-8"
    )

    timings = []
    for _ in range(20):
        started = time.perf_counter()
        file_sha256(target)
        timings.append((time.perf_counter() - started) * 1000)
    assert statistics.median(timings) < 2


def test_preview_shows_on_disk_mtime(tmp_path: Path) -> None:
    target = tmp_path / "app.py"
    target.write_text("x = 1\n", encoding="utf-8")
    preview = _edit(tmp_path).preview(
        {"path": "app.py", "old_text": "x = 1", "new_text": "x = 2"}
    )
    assert preview.startswith("On disk: modified ")
