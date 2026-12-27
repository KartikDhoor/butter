"""Tests for the three-stage fuzzy edit matcher (Session 7.6)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from butter.config import load_config
from butter.permissions import WorkspaceGuard
from butter.tools import BackupStore, EditFileTool
from butter.tools.fs_write import resolve_edit_text


def _tool(tmp_path: Path, threshold: float = 0.90) -> tuple[EditFileTool, BackupStore]:
    store = BackupStore(workspace_root=tmp_path, session_id="fuzzy")
    tool = EditFileTool(
        guard=WorkspaceGuard(tmp_path),
        backup_store=store,
        fuzzy_threshold=threshold,
    )
    return tool, store


def test_missing_blank_line_applies_via_stage_two(tmp_path: Path) -> None:
    target = tmp_path / "notes.txt"
    target.write_text("x = 1\n\ny = 2\n", encoding="utf-8")
    tool, store = _tool(tmp_path)

    res = tool.execute(
        {"path": "notes.txt", "old_text": "x = 1\ny = 2", "new_text": "x = 1\ny = 3"}
    )

    assert res.ok is True
    assert target.read_text(encoding="utf-8") == "x = 1\ny = 3\n"
    assert "fuzzy match applied" in res.output
    assert len(store.list_entries()) == 1


def test_indent_too_shallow_keeps_file_indentation(tmp_path: Path) -> None:
    target = tmp_path / "app.py"
    target.write_text(
        "class A:\n    def save(self):\n        return 1\n", encoding="utf-8"
    )
    tool, _ = _tool(tmp_path)

    res = tool.execute(
        {
            "path": "app.py",
            "old_text": "def save(self):\n    return 1",
            "new_text": "def save(self):\n    return 42",
        }
    )

    assert res.ok is True
    assert target.read_text(encoding="utf-8") == (
        "class A:\n    def save(self):\n        return 42\n"
    )


def test_trailing_whitespace_difference_applies(tmp_path: Path) -> None:
    target = tmp_path / "data.txt"
    target.write_text("a = 1   \nb = 2\n", encoding="utf-8")
    tool, _ = _tool(tmp_path)

    res = tool.execute(
        {"path": "data.txt", "old_text": "a = 1\nb = 2", "new_text": "a = 10\nb = 2"}
    )

    assert res.ok is True
    assert target.read_text(encoding="utf-8") == "a = 10\nb = 2\n"


def test_two_distant_regions_are_rejected_without_a_backup(tmp_path: Path) -> None:
    target = tmp_path / "dup.txt"
    target.write_text("x = 1\ny = 2\nz = 3\n\nx = 1\ny = 2\nz = 3\n", encoding="utf-8")
    tool, store = _tool(tmp_path)
    before = target.read_text(encoding="utf-8")

    res = tool.execute(
        {"path": "dup.txt", "old_text": "x = 1\ny = 2\nz = 3", "new_text": "q"}
    )

    assert res.ok is False
    assert "matches 2 places" in res.output
    assert target.read_text(encoding="utf-8") == before
    assert store.list_entries() == []


def test_hallucinated_line_is_rejected_with_nearest_region(tmp_path: Path) -> None:
    target = tmp_path / "calc.py"
    target.write_text(
        "def add(a, b):\n    total = a + b\n    return total\n", encoding="utf-8"
    )
    tool, _ = _tool(tmp_path)
    before = target.read_text(encoding="utf-8")

    res = tool.execute(
        {
            "path": "calc.py",
            "old_text": (
                "def add(a, b):\n"
                "    result = a * b + a * b + a * b\n"
                "    return total"
            ),
            "new_text": "whatever",
        }
    )

    assert res.ok is False
    assert "old_text not found" in res.output
    assert "nearest region" in res.output
    assert "lines 1-3" in res.output
    assert "| def add(a, b):" in res.output
    assert target.read_text(encoding="utf-8") == before


def test_tabs_are_preserved_when_file_uses_tabs(tmp_path: Path) -> None:
    target = tmp_path / "tabbed.py"
    target.write_text("def f():\n\treturn 1\n", encoding="utf-8")
    tool, _ = _tool(tmp_path)

    res = tool.execute(
        {
            "path": "tabbed.py",
            "old_text": "def f():\n    return 1",
            "new_text": "def f():\n    return 2",
        }
    )

    assert res.ok is True
    assert target.read_text(encoding="utf-8") == "def f():\n\treturn 2\n"


def test_crlf_file_keeps_crlf_endings(tmp_path: Path) -> None:
    target = tmp_path / "win.txt"
    target.write_bytes(b"x = 1\r\ny = 2\r\n")
    tool, _ = _tool(tmp_path)

    res = tool.execute(
        {"path": "win.txt", "old_text": "x = 1\ny = 2", "new_text": "x = 10\ny = 2"}
    )

    assert res.ok is True
    assert target.read_bytes() == b"x = 10\r\ny = 2\r\n"


def test_unicode_text_applies_via_stage_two(tmp_path: Path) -> None:
    target = tmp_path / "unicode.txt"
    target.write_text("caf\u00e9 = 1\nna\u00efve = 2\n", encoding="utf-8")
    tool, _ = _tool(tmp_path)

    res = tool.execute(
        {
            "path": "unicode.txt",
            "old_text": "caf\u00e9 = 1\n na\u00efve = 2",
            "new_text": "caf\u00e9 = 1\nna\u00efve = 3",
        }
    )

    assert res.ok is True
    assert target.read_text(encoding="utf-8") == "caf\u00e9 = 1\nna\u00efve = 3\n"


def test_stage_three_reports_similarity_and_shows_diff(tmp_path: Path) -> None:
    target = tmp_path / "numbers.txt"
    target.write_text("a = 1\nb = 2\nc = 3\n", encoding="utf-8")
    tool, _ = _tool(tmp_path)

    res = tool.execute(
        {
            "path": "numbers.txt",
            "old_text": "a = 1\nb = 20\nc = 3",
            "new_text": "a = 1\nb = 40\nc = 3",
        }
    )

    assert res.ok is True
    assert "fuzzy match applied" in res.output
    assert "verify the diff" in res.output
    assert "%" in res.output
    assert "-b = 2" in res.output
    assert "+b = 40" in res.output
    assert target.read_text(encoding="utf-8") == "a = 1\nb = 40\nc = 3\n"


def test_threshold_one_disables_stage_three(tmp_path: Path) -> None:
    target = tmp_path / "numbers.txt"
    target.write_text("a = 1\nb = 2\nc = 3\n", encoding="utf-8")
    tool, _ = _tool(tmp_path, threshold=1.0)
    before = target.read_text(encoding="utf-8")

    res = tool.execute(
        {"path": "numbers.txt", "old_text": "a = 1\nb = 20\nc = 3", "new_text": "changed"}
    )

    assert res.ok is False
    assert "old_text not found" in res.output
    assert target.read_text(encoding="utf-8") == before


def test_threshold_one_still_allows_whitespace_stage(tmp_path: Path) -> None:
    target = tmp_path / "notes.txt"
    target.write_text("x = 1\n\ny = 2\n", encoding="utf-8")
    tool, _ = _tool(tmp_path, threshold=1.0)

    res = tool.execute(
        {"path": "notes.txt", "old_text": "x = 1\ny = 2", "new_text": "x = 1\ny = 3"}
    )

    assert res.ok is True
    assert target.read_text(encoding="utf-8") == "x = 1\ny = 3\n"


@pytest.mark.parametrize("threshold", [0.90, 0.95])
def test_fuzzy_never_applies_when_two_candidates_match(
    tmp_path: Path, threshold: float
) -> None:
    target = tmp_path / "two.txt"
    target.write_text(
        "# start\nvalue = 1\n# end\n\n# start\nvalue = 2\n# end\n", encoding="utf-8"
    )
    tool, store = _tool(tmp_path, threshold=threshold)
    before = target.read_text(encoding="utf-8")

    res = tool.execute(
        {"path": "two.txt", "old_text": "# start\nvalue = 0\n# end", "new_text": "x"}
    )

    assert res.ok is False
    assert "matches 2 places" in res.output
    assert target.read_text(encoding="utf-8") == before
    assert store.list_entries() == []


def test_exact_match_reports_no_fuzzy_note(tmp_path: Path) -> None:
    target = tmp_path / "exact.txt"
    target.write_text("alpha\nbeta\n", encoding="utf-8")
    tool, _ = _tool(tmp_path)

    res = tool.execute({"path": "exact.txt", "old_text": "beta", "new_text": "gamma"})

    assert res.ok is True
    assert "fuzzy match applied" not in res.output
    assert target.read_text(encoding="utf-8") == "alpha\ngamma\n"


def test_stage_two_preview_shows_real_diff(tmp_path: Path) -> None:
    target = tmp_path / "preview.txt"
    target.write_text("x = 1\n\ny = 2\n", encoding="utf-8")
    tool, _ = _tool(tmp_path)

    preview = tool.preview(
        {"path": "preview.txt", "old_text": "x = 1\ny = 2", "new_text": "x = 1\ny = 9"}
    )

    assert "-y = 2" in preview
    assert "+y = 9" in preview
    assert "On disk: modified" in preview


def test_resolve_edit_text_is_pure(tmp_path: Path) -> None:
    text = "a\nb\n"
    result = resolve_edit_text(text, "a", "z")
    assert result.stage == "exact"
    assert result.updated_text == "z\nb\n"
    assert text == "a\nb\n"


def test_config_edit_fuzzy_threshold_from_section_and_env(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / ".butter").mkdir()
    (tmp_path / ".butter" / "config.toml").write_text(
        "[edit]\nfuzzy_threshold = 0.8\n", encoding="utf-8"
    )
    loaded = load_config(workspace_root=tmp_path, global_config_dir=tmp_path / "g", env={})
    assert loaded.config.edit_fuzzy_threshold == pytest.approx(0.8)
    assert loaded.sources["edit_fuzzy_threshold"].startswith("project")

    loaded_env = load_config(
        workspace_root=tmp_path,
        global_config_dir=tmp_path / "g",
        env={"BUTTER_EDIT_FUZZY_THRESHOLD": "1.0"},
    )
    assert loaded_env.config.edit_fuzzy_threshold == 1.0

    (tmp_path / ".butter" / "config.toml").write_text(
        "[edit]\nfuzzy_threshold = 0\n", encoding="utf-8"
    )
    with pytest.raises(ValueError, match="edit.fuzzy_threshold"):
        load_config(workspace_root=tmp_path, global_config_dir=tmp_path / "g", env={})


def test_backup_index_keeps_task_and_action_fields(tmp_path: Path) -> None:
    target = tmp_path / "f.txt"
    target.write_text("a\n", encoding="utf-8")
    store = BackupStore(workspace_root=tmp_path, session_id="s")
    store.begin_task("t-1")
    store.create_backup(target, tool_name="edit_file")
    raw = json.loads(store.index_path.read_text(encoding="utf-8"))
    entry = raw["entries"][0]
    assert entry["task_id"] == "t-1"
    assert entry["action"] == "modified"
    assert entry["post_hash"] is None
