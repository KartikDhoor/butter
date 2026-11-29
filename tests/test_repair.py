"""Unit tests for automatic tool call argument repair (Part 3 Section 9.2)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from butter.core import Risk, ToolCall, ToolResult
from butter.permissions import PermissionPolicy, WorkspaceGuard
from butter.tools import Tool, ToolExecutor, ToolRegistry
from butter.tools.read_tools import ReadFileTool, SearchFilesTool
from butter.tools.repair import repair_tool_arguments


class SampleTool(Tool):
    """Test tool declaring multiple typed properties, aliases, and defaults."""

    name = "sample_tool"
    description = "Sample tool for testing argument repair."
    description_short = "Sample tool."
    risk = Risk.READ
    parameters = {
        "type": "object",
        "properties": {
            "path": {"type": "string"},
            "count": {"type": "integer", "default": 10},
            "ratio": {"type": "number"},
            "active": {"type": "boolean", "default": True},
            "tags": {"type": "array"},
        },
        "required": ["path"],
    }
    aliases = {"custom_file": "path"}
    max_output_chars = 200

    def execute(self, args: dict[str, Any], context: Any = None) -> ToolResult:
        return ToolResult(ok=True, output=f"executed with path={args.get('path')}")


def test_repair_json_string_arguments() -> None:
    """JSON string arguments are parsed into a dictionary."""
    tool = SampleTool()

    # Standard JSON string
    args, repairs = repair_tool_arguments(tool, '{"path": "src/main.py", "count": 5}')
    assert args == {"path": "src/main.py", "count": 5, "active": True}
    assert any("Parsed JSON string" in r for r in repairs)

    # Markdown fenced JSON string
    fenced = "```json\n{\"path\": \"src/app.py\"}\n```"
    args2, repairs2 = repair_tool_arguments(tool, fenced)
    assert args2["path"] == "src/app.py"
    assert any("Parsed JSON string" in r for r in repairs2)

    # Unquoted identifiers regex repair
    unquoted = '{path: "src/unquoted.py", count: 7}'
    args3, _ = repair_tool_arguments(tool, unquoted)
    assert args3["path"] == "src/unquoted.py"
    assert args3["count"] == 7


def test_repair_unwrap_envelopes() -> None:
    """Stray envelope wrappers such as {"parameters": {...}} are unwrapped."""
    tool = SampleTool()

    wrapped1 = {"parameters": {"path": "src/wrapped.py", "count": 3}}
    args1, repairs1 = repair_tool_arguments(tool, wrapped1)
    assert args1["path"] == "src/wrapped.py"
    assert args1["count"] == 3
    assert any("Unwrapped 'parameters' envelope" in r for r in repairs1)

    wrapped2 = {"arguments": '{"path": "src/wrapped_str.py"}'}
    args2, repairs2 = repair_tool_arguments(tool, wrapped2)
    assert args2["path"] == "src/wrapped_str.py"
    assert any("envelope" in r for r in repairs2)


def test_repair_common_aliases() -> None:
    """Common small-model aliases are mapped to canonical schema property names."""
    tool = SampleTool()

    for alias in ["file", "filepath", "filename", "target"]:
        args, repairs = repair_tool_arguments(tool, {alias: "src/code.py"})
        assert args["path"] == "src/code.py"
        assert alias not in args
        assert any(f"Mapped alias '{alias}' -> 'path'" in r for r in repairs)

    # Tool-specific alias
    args_custom, repairs_custom = repair_tool_arguments(tool, {"custom_file": "src/custom.py"})
    assert args_custom["path"] == "src/custom.py"
    assert any("custom_file" in r for r in repairs_custom)


def test_repair_clean_path_strings_and_quotes() -> None:
    """Surrounding quotation marks and spaces are stripped from string arguments."""
    tool = SampleTool()

    args1, repairs1 = repair_tool_arguments(tool, {"path": "  'src/quoted.py'  "})
    assert args1["path"] == "src/quoted.py"
    assert any("Stripped quotes" in r for r in repairs1)

    args2, repairs2 = repair_tool_arguments(tool, {"path": ' "src/double_quoted.py" '})
    assert args2["path"] == "src/double_quoted.py"


def test_repair_type_coercion() -> None:
    """Numbers, booleans, and arrays are coerced to declared schema types."""
    tool = SampleTool()

    raw = {
        "path": "src/test.py",
        "count": "42",
        "ratio": "3.14",
        "active": "false",
        "tags": "standalone_tag",
    }
    repaired, repairs = repair_tool_arguments(tool, raw)

    assert repaired["count"] == 42
    assert isinstance(repaired["count"], int)
    assert repaired["ratio"] == 3.14
    assert isinstance(repaired["ratio"], float)
    assert repaired["active"] is False
    assert repaired["tags"] == ["standalone_tag"]
    assert any("Coerced 'count'" in r for r in repairs)
    assert any("Coerced 'active'" in r for r in repairs)


def test_repair_boolean_coercion_variants() -> None:
    """Truthy and falsy strings are correctly converted to booleans."""
    tool = SampleTool()

    truthy_vals = ["true", "True", "1", "yes", "t"]
    for tv in truthy_vals:
        res, _ = repair_tool_arguments(tool, {"path": "a", "active": tv})
        assert res["active"] is True

    falsy_vals = ["false", "False", "0", "no", "f"]
    for fv in falsy_vals:
        res, _ = repair_tool_arguments(tool, {"path": "a", "active": fv})
        assert res["active"] is False


def test_repair_apply_defaults() -> None:
    """Declared schema defaults are injected when optional properties are omitted."""
    tool = SampleTool()

    args, repairs = repair_tool_arguments(tool, {"path": "src/app.py"})
    assert args["count"] == 10
    assert args["active"] is True
    assert any("Applied default for 'count'" in r for r in repairs)


def test_repair_filter_extra_arguments() -> None:
    """Unknown extra arguments not in tool schema are dropped with notes."""
    tool = SampleTool()

    raw = {
        "path": "src/app.py",
        "random_extra": "drop_me",
        "another_hallucination": 123,
    }
    args, repairs = repair_tool_arguments(tool, raw)

    assert "random_extra" not in args
    assert "another_hallucination" not in args
    assert args["path"] == "src/app.py"
    assert any("Dropped unknown argument 'random_extra'" in r for r in repairs)


def test_executor_end_to_end_repair_read_file(tmp_path: Path) -> None:
    """ToolExecutor repairs malformed calls to ReadFileTool and executes cleanly."""
    guard = WorkspaceGuard(root=tmp_path)
    file_path = tmp_path / "hello.txt"
    file_path.write_text("line1\nline2\nline3", encoding="utf-8")

    registry = ToolRegistry()
    read_tool = ReadFileTool()
    registry.register(read_tool)
    executor = ToolExecutor(registry=registry, policy=PermissionPolicy(), guard=guard)

    # Malformed call with:
    # 1. Alias: "filepath" instead of "path"
    # 2. Quoted and padded path: " 'hello.txt' "
    # 3. Stringified numbers: "start": "1", "end": "2"
    # 4. Stray envelope: {"parameters": {...}}
    malformed_call = ToolCall(
        id="c_malformed",
        name="read_file",
        arguments={
            "parameters": {
                "filepath": " 'hello.txt' ",
                "start": "1",
                "end": "2",
                "hallucinated_param": True,
            }
        },
    )

    result = executor.run(malformed_call)

    assert result.ok is True
    assert "line1" in result.output
    assert "line2" in result.output
    # Verify audit log captures clean repaired arguments
    audit = executor.audit_log[0]
    assert audit.step == "executed"
    assert audit.arguments["path"] == "hello.txt"
    assert audit.arguments["start_line"] == 1
    assert audit.arguments["end_line"] == 2
    assert "hallucinated_param" not in audit.arguments


def test_executor_end_to_end_repair_search_files(tmp_path: Path) -> None:
    """ToolExecutor repairs alias keys (query/search) for SearchFilesTool."""
    guard = WorkspaceGuard(root=tmp_path)
    (tmp_path / "code.py").write_text("def find_me(): pass", encoding="utf-8")

    registry = ToolRegistry()
    registry.register(SearchFilesTool())
    executor = ToolExecutor(registry=registry, policy=PermissionPolicy(), guard=guard)

    # Stringified call with JSON string and "query" alias
    call = ToolCall(
        id="c_search",
        name="search_files",
        arguments='{"query": "find_me", "dir": "."}',  # type: ignore[arg-type]
    )

    result = executor.run(call)

    assert result.ok is True
    assert "code.py:1: def find_me(): pass" in result.output
    assert executor.audit_log[0].arguments["pattern"] == "find_me"
    assert executor.audit_log[0].arguments["path"] == "."


def test_executor_irreparable_call_fails_gracefully(tmp_path: Path) -> None:
    """Truly broken calls fail validation safely and log validate_failed."""
    guard = WorkspaceGuard(root=tmp_path)
    registry = ToolRegistry()
    registry.register(ReadFileTool())
    executor = ToolExecutor(registry=registry, policy=PermissionPolicy(), guard=guard)

    # Missing required path parameter, no alias provided
    call = ToolCall(id="c_bad", name="read_file", arguments={"completely_wrong": "foo"})
    result = executor.run(call)

    assert result.ok is False
    assert "Schema validation error" in result.output
    assert executor.audit_log[0].step == "validate_failed"


def test_repair_edge_cases() -> None:
    """Additional edge cases for repair: non-dict inputs, array JSON string, float int."""
    tool = SampleTool()

    # Raw string that cannot be parsed as JSON
    args_err, repairs_err = repair_tool_arguments(tool, "this is definitely not json")
    assert args_err == {}
    assert "Failed to parse string" in repairs_err[0]

    # Non-dict/non-string raw arguments
    args_list, repairs_list = repair_tool_arguments(tool, [1, 2, 3])
    assert args_list == {}
    assert "expected object" in repairs_list[0]

    # Array as JSON string
    args_arr, _ = repair_tool_arguments(tool, {"path": "p", "tags": '["tag1", "tag2"]'})
    assert args_arr["tags"] == ["tag1", "tag2"]

    # Float int coercion
    args_float_int, _ = repair_tool_arguments(tool, {"path": "p", "count": 25.0})
    assert args_float_int["count"] == 25
    assert isinstance(args_float_int["count"], int)

    # Number to boolean
    args_num_bool, _ = repair_tool_arguments(tool, {"path": "p", "active": 1})
    assert args_num_bool["active"] is True

    # Int to string coercion
    args_str_coerce, _ = repair_tool_arguments(tool, {"path": 9999})
    assert args_str_coerce["path"] == "9999"

