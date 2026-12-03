"""Unit tests for the ToolExecutor six-step safety pipeline."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from butter.core import Risk, ToolCall, ToolResult
from butter.permissions import PathEscape, PermissionPolicy, WorkspaceGuard
from butter.tools import SchemaValidationError, Tool, ToolExecutor, ToolRegistry


class MockReadTool(Tool):
    """A standard READ tool for testing the executor."""

    name = "read_file_mock"
    description = "Mock read tool for reading file contents safely."
    description_short = "Read file mock."
    risk = Risk.READ
    parameters = {
        "type": "object",
        "properties": {
            "path": {"type": "string"},
            "lines": {"type": "integer"},
        },
        "required": ["path"],
    }
    max_output_chars = 100

    def __init__(self, output: str = "contents of file") -> None:
        super().__init__()
        self.preset_output = output
        self.executed = False

    def execute(self, args: dict[str, Any], context: Any = None) -> ToolResult:
        self.executed = True
        return ToolResult(ok=True, output=self.preset_output)


class MockWriteTool(Tool):
    """A WRITE tool for testing permission denial."""

    name = "write_file_mock"
    description = "Mock write tool for modifying files."
    description_short = "Write file mock."
    risk = Risk.WRITE
    parameters = {
        "type": "object",
        "properties": {
            "path": {"type": "string"},
            "content": {"type": "string"},
        },
        "required": ["path", "content"],
    }
    max_output_chars = 500

    def __init__(self) -> None:
        super().__init__()
        self.executed = False

    def execute(self, args: dict[str, Any], context: Any = None) -> ToolResult:
        self.executed = True
        return ToolResult(ok=True, output="wrote content", changed_files=[args["path"]])


class MockCrashingTool(Tool):
    """A tool that raises an unexpected exception during execution."""

    name = "crashing_tool"
    description = "A tool that throws an unexpected exception."
    description_short = "Crashing tool."
    risk = Risk.READ
    parameters = {"type": "object", "properties": {}}
    max_output_chars = 500

    def execute(self, args: dict[str, Any], context: Any = None) -> ToolResult:
        raise RuntimeError("Unexpected internal crash inside tool execution!")


@pytest.fixture
def workspace_env(tmp_path: Path) -> tuple[WorkspaceGuard, Path]:
    ws = tmp_path / "workspace"
    ws.mkdir()
    guard = WorkspaceGuard(root=ws)
    return guard, ws


class TestToolExecutorPipeline:
    """Tests covering the full ToolExecutor pipeline and rejection ordering."""

    def test_happy_path_read_tool(self, workspace_env: tuple[WorkspaceGuard, Path]) -> None:
        guard, root = workspace_env
        registry = ToolRegistry()
        tool = MockReadTool(output="hello world")
        registry.register(tool)
        policy = PermissionPolicy()
        executor = ToolExecutor(registry=registry, policy=policy, guard=guard)

        call = ToolCall(id="c1", name="read_file_mock", arguments={"path": "src/main.py"})
        result = executor.run(call)

        # 1. Output conforms
        assert result.ok is True
        assert result.output == "hello world"
        assert result.truncated_from is None
        assert tool.executed is True

        # 2. Audit log recorded all six steps
        assert len(executor.audit_log) == 1
        entry = executor.audit_log[0]
        assert entry.tool_name == "read_file_mock"
        assert entry.arguments == {"path": "src/main.py"}
        assert entry.step == "executed"
        assert entry.decision is not None
        assert entry.decision.allowed is True
        assert "Auto-allowed" in entry.decision.reason
        assert entry.result is result

    def test_lookup_failure_for_unknown_tool(self, tmp_path: Path) -> None:
        registry = ToolRegistry()
        policy = PermissionPolicy()
        executor = ToolExecutor(registry=registry, policy=policy, guard=WorkspaceGuard(tmp_path))

        result = executor.run("unknown_tool", {"arg": "val"})
        assert result.ok is False
        assert "Unknown tool 'unknown_tool'" in result.output
        assert len(executor.audit_log) == 1
        assert executor.audit_log[0].step == "lookup_failed"

    def test_rejection_step_1_invalid_schema_never_confines_or_executes(
        self, workspace_env: tuple[WorkspaceGuard, Path]
    ) -> None:
        guard, _ = workspace_env
        registry = ToolRegistry()
        tool = MockReadTool()
        registry.register(tool)
        policy = PermissionPolicy()
        executor = ToolExecutor(registry=registry, policy=policy, guard=guard)

        # Missing required parameter "path"
        result = executor.run("read_file_mock", {"lines": 10})
        assert result.ok is False
        assert "Schema validation error" in result.output
        assert "Missing required field 'path'" in result.output

        # Tool execution was NEVER reached
        assert tool.executed is False

        # Audit log records validate_failed
        assert len(executor.audit_log) == 1
        assert executor.audit_log[0].step == "validate_failed"
        assert executor.audit_log[0].decision is None

    def test_rejection_step_2_path_escape_never_checks_permission_or_executes(
        self, workspace_env: tuple[WorkspaceGuard, Path]
    ) -> None:
        guard, _ = workspace_env
        registry = ToolRegistry()
        tool = MockReadTool()
        registry.register(tool)
        policy = PermissionPolicy()
        executor = ToolExecutor(registry=registry, policy=policy, guard=guard)

        # Valid schema (path is string), but escapes workspace
        escape_path = "../../Windows/System32/cmd.exe"
        result = executor.run("read_file_mock", {"path": escape_path})

        assert result.ok is False
        assert "Path confinement escape blocked" in result.output
        assert escape_path in result.output

        # Permission check and execution were NEVER reached
        assert tool.executed is False

        # Audit log records confine_failed
        assert len(executor.audit_log) == 1
        assert executor.audit_log[0].step == "confine_failed"
        assert executor.audit_log[0].decision is None

    def test_rejection_step_3_permission_denied_never_executes(
        self, workspace_env: tuple[WorkspaceGuard, Path]
    ) -> None:
        guard, _ = workspace_env
        registry = ToolRegistry()
        write_tool = MockWriteTool()
        registry.register(write_tool)
        policy = PermissionPolicy()  # only READ allowed by default
        executor = ToolExecutor(registry=registry, policy=policy, guard=guard)

        # Valid schema and safe path, but WRITE is denied
        result = executor.run(
            "write_file_mock", {"path": "src/app.py", "content": "print(1)"}
        )

        assert result.ok is False
        assert "Permission denied for tool 'write_file_mock'" in result.output
        assert "requires write permission" in result.output

        # Tool was NEVER executed
        assert write_tool.executed is False

        # Audit log records permission_denied with Decision carrying reason
        assert len(executor.audit_log) == 1
        entry = executor.audit_log[0]
        assert entry.step == "permission_denied"
        assert entry.decision is not None
        assert entry.decision.allowed is False
        assert "requires write permission" in entry.decision.reason

    def test_crashing_tool_returns_ok_false_never_crashes(self, tmp_path: Path) -> None:
        registry = ToolRegistry()
        tool = MockCrashingTool()
        registry.register(tool)
        policy = PermissionPolicy()
        executor = ToolExecutor(registry=registry, policy=policy, guard=WorkspaceGuard(tmp_path))

        result = executor.run("crashing_tool", {})
        assert result.ok is False
        assert "Tool execution failed for 'crashing_tool'" in result.output
        assert "RuntimeError" in result.output
        assert "Unexpected internal crash" in result.output

        # Audit log recorded executed step
        assert len(executor.audit_log) == 1
        assert executor.audit_log[0].step == "executed"

    def test_output_capping_and_truncation(
        self, workspace_env: tuple[WorkspaceGuard, Path]
    ) -> None:
        guard, _ = workspace_env
        registry = ToolRegistry()
        # Mock tool has max_output_chars = 100
        large_content = "X" * 350
        tool = MockReadTool(output=large_content)
        registry.register(tool)
        policy = PermissionPolicy()
        executor = ToolExecutor(registry=registry, policy=policy, guard=guard)

        result = executor.run("read_file_mock", {"path": "safe.txt"})

        assert result.ok is True
        assert result.truncated_from == 350
        assert len(result.output) > 100  # contains capped text + notice
        assert result.output.startswith("X" * 100)
        assert "[Output truncated from 350 to 100 chars]" in result.output


class TestToolExecutorIndividualSteps:
    """Direct tests for individual executor steps ensuring modularity."""

    def test_validate_step_directly(self, tmp_path: Path) -> None:
        registry = ToolRegistry()
        executor = ToolExecutor(
            registry=registry, policy=PermissionPolicy(), guard=WorkspaceGuard(tmp_path)
        )
        tool = MockReadTool()

        # Passes
        executor.validate_step(tool, {"path": "valid.txt"})

        # Fails
        with pytest.raises(SchemaValidationError):
            executor.validate_step(tool, {"path": 12345})

    def test_confine_step_directly_with_various_arguments(
        self, workspace_env: tuple[WorkspaceGuard, Path]
    ) -> None:
        guard, _ = workspace_env
        registry = ToolRegistry()
        executor = ToolExecutor(registry=registry, policy=PermissionPolicy(), guard=guard)

        class MultiPathTool(Tool):
            name = "multi_path"
            description = "Multi path tool full."
            description_short = "Multi path short."
            risk = Risk.READ
            parameters = {"type": "object", "properties": {}}
            path_parameters = ("custom_path",)

            def execute(self, args: dict[str, Any], context: Any = None) -> ToolResult:
                return ToolResult(ok=True, output="")

        tool = MultiPathTool()

        # Valid relative paths pass
        executor.confine_step(tool, {"custom_path": "a/b/c.txt", "file": "safe.py"})

        # Escapes in standard key
        with pytest.raises(PathEscape):
            executor.confine_step(tool, {"dir": "../../outside"})

        # Escapes in custom declared path_parameters
        with pytest.raises(PathEscape):
            executor.confine_step(tool, {"custom_path": "C:/Windows"})

        # List of paths
        executor.confine_step(tool, {"file": ["file1.txt", "file2.txt"]})
        with pytest.raises(PathEscape):
            executor.confine_step(tool, {"file": ["file1.txt", "../../secret.txt"]})

    def test_executor_requires_guard(self) -> None:
        with pytest.raises(TypeError):
            ToolExecutor(registry=ToolRegistry(), policy=PermissionPolicy())  # type: ignore[call-arg]

    def test_permission_step_and_custom_policy(self) -> None:
        registry = ToolRegistry()
        tool_read = MockReadTool()
        tool_write = MockWriteTool()
        registry.register(tool_read)
        registry.register(tool_write)

        # Default policy: READ allowed, WRITE denied
        policy_default = PermissionPolicy()
        dec_read = policy_default.decide(tool_read, {})
        assert dec_read.allowed is True
        assert dec_read.reason != ""

        dec_write = policy_default.decide(tool_write, {})
        assert dec_write.allowed is False
        assert dec_write.reason != ""

        # Custom policy allowing WRITE
        policy_custom = PermissionPolicy(allowed_risks={Risk.READ, Risk.WRITE})
        dec_write_custom = policy_custom.decide(tool_write, {})
        assert dec_write_custom.allowed is True
        assert "Auto-allowed" in dec_write_custom.reason

    def test_cap_step_not_truncating_when_under_limit(self, tmp_path: Path) -> None:
        executor = ToolExecutor(
            registry=ToolRegistry(),
            policy=PermissionPolicy(),
            guard=WorkspaceGuard(tmp_path),
        )
        tool = MockReadTool()
        tool.max_output_chars = 100

        result = ToolResult(ok=True, output="short")
        capped = executor.cap_step(tool, result)
        assert capped.output == "short"
        assert capped.truncated_from is None
