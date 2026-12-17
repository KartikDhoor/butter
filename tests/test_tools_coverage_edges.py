"""Additional edge tests to keep tools/ coverage above the 96.5% floor."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from butter.core import Risk, ToolResult
from butter.tools import Tool
from butter.tools.base import Tool as BaseTool
from butter.tools.read_tools import (
    ReadFileTool,
    SearchFilesTool,
    _is_binary_file,
    _resolve_tool_path,
)
from butter.tools.repair import repair_tool_arguments


class _RepairTool(Tool):
    name = "repair_edge_tool"
    description = "Tool for repair edge cases."
    description_short = "Repair edge cases."
    risk = Risk.READ
    parameters = {
        "type": "object",
        "properties": {
            "path": {"type": "string"},
            "count": {"type": "integer"},
            "ratio": {"type": "number"},
            "active": {"type": "boolean"},
            "tags": {"type": "array"},
        },
        "required": ["path"],
    }

    def execute(self, args: dict[str, Any], context: Any = None) -> ToolResult:
        return ToolResult(ok=True, output="ok")


def test_resolve_tool_path_without_guard_or_context(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    (tmp_path / "a.txt").write_text("x", encoding="utf-8")
    assert _resolve_tool_path(" 'a.txt' ") == (tmp_path / "a.txt").resolve()
    assert _resolve_tool_path("   ") == tmp_path.resolve()


def test_is_binary_file_returns_false_on_oserror(tmp_path: Path) -> None:
    assert _is_binary_file(tmp_path) is False


def test_read_file_returns_error_when_read_text_raises(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "a.txt").write_text("content", encoding="utf-8")

    def fail_read_text(self: Path, *args: Any, **kwargs: Any) -> str:
        raise OSError("read denied")

    monkeypatch.setattr(Path, "read_text", fail_read_text)
    result = ReadFileTool(root=tmp_path).execute({"path": "a.txt"})
    assert result.ok is False
    assert "Error reading file" in result.output


def test_search_files_wildcard_and_read_error_are_handled(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "a.txt").write_text("abc123", encoding="utf-8")
    tool = SearchFilesTool(root=tmp_path)
    wildcard = tool.execute({"pattern": "abc*"})
    assert wildcard.ok is True
    assert "a.txt:1" in wildcard.output

    def fail_read_text(self: Path, *args: Any, **kwargs: Any) -> str:
        raise OSError("read denied")

    monkeypatch.setattr(Path, "read_text", fail_read_text)
    skipped = tool.execute({"pattern": "abc123"})
    assert skipped.ok is True
    assert "No matches found" in skipped.output


def test_repair_invalid_coercions_are_left_for_validation() -> None:
    tool = _RepairTool()
    args, _ = repair_tool_arguments(
        tool,
        {
            "path": "a",
            "count": "not-an-int",
            "ratio": "not-a-float",
            "active": "maybe",
            "tags": "not-json",
        },
    )
    assert args["count"] == "not-an-int"
    assert args["ratio"] == "not-a-float"
    assert args["active"] == "maybe"
    assert args["tags"] == ["not-json"]

    args_bool_num, _ = repair_tool_arguments(tool, {"path": "a", "active": 1})
    assert args_bool_num["active"] is True


def test_compact_tool_schema_keeps_non_dict_property() -> None:
    class WeirdTool(BaseTool):
        name = "weird_tool"
        description = "Weird schema."
        description_short = "Weird."
        risk = Risk.READ
        parameters = {
            "type": "object",
            "properties": {"normal": {"type": "string", "description": "d"}, "odd": "raw"},
        }

        def execute(self, args: dict[str, Any], context: Any = None) -> ToolResult:
            return ToolResult(ok=True, output="ok")

    spec = WeirdTool().to_ollama_tool(compact=True)
    props = spec["function"]["parameters"]["properties"]
    assert props["normal"] == {"type": "string"}
    assert props["odd"] == "raw"
