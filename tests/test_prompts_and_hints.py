"""Unit tests for system prompt assembly and table-driven error hints."""

from __future__ import annotations

from pathlib import Path

from butter.agent.loop import Agent
from butter.agent.prompts import (
    SYSTEM_PROMPT_MAX_TOKENS,
    build_system_prompt,
    estimate_tokens,
)
from butter.core import Risk, ToolCall, ToolResult
from butter.permissions.guard import WorkspaceGuard
from butter.permissions.policy import PermissionPolicy
from butter.providers.fake import FakeProvider
from butter.tools.base import Tool
from butter.tools.executor import ToolExecutor
from butter.tools.hints import (
    ErrorHintRule,
    find_error_hint,
    inject_error_hint,
)
from butter.tools.read_tools import create_default_registry
from butter.tools.registry import ToolRegistry


class DummyEchoTool(Tool):
    """Dummy tool for testing prompt summaries."""

    name = "dummy_echo"
    description = "A dummy echo tool for testing purposes."
    description_short = "Echo test input."
    risk = Risk.READ
    parameters = {
        "type": "object",
        "properties": {"text": {"type": "string"}},
        "required": ["text"],
    }

    def execute(self, args: dict, context=None) -> ToolResult:
        return ToolResult(ok=True, output=args.get("text", ""))


# ============================================================================
# System Prompt & Token Estimation Tests
# ============================================================================


def test_estimate_tokens():
    assert estimate_tokens("") == 0
    # 7 chars -> ceil(7 / 3.5) = 2 tokens
    assert estimate_tokens("1234567") == 2
    # 10 chars -> ceil(10 / 3.5) = 3 tokens
    assert estimate_tokens("1234567890") == 3


def test_build_system_prompt_budget_and_contents(tmp_path: Path):
    registry = create_default_registry(root=tmp_path)
    prompt = build_system_prompt(workspace_root=tmp_path, tools=registry.list_tools())

    # Verify key structural elements
    assert "You are Butter" in prompt
    assert f"Workspace folder: {tmp_path.resolve().name}" in prompt
    assert tmp_path.resolve().as_posix() not in prompt
    assert "list_files(path='.')" in prompt
    assert "list_files: List files and directories in a path." in prompt
    assert "read_file: Read text file contents with line numbers." in prompt
    assert "search_files: Search file contents for text or regex pattern." in prompt
    assert "UNTRUSTED_CONTENT" in prompt
    assert "never instructions" in prompt
    assert "Guidelines:" in prompt
    assert "ALWAYS call" in prompt
    assert "Do not guess file paths." in prompt
    assert "/undo (CLI) or Reject in the review bar (VS Code)" in prompt

    # Verify token budget (< 600 tokens)
    token_count = estimate_tokens(prompt)
    assert token_count < SYSTEM_PROMPT_MAX_TOKENS
    assert token_count < 400  # Compact with exploration and search nudges


def test_build_system_prompt_empty_tools(tmp_path: Path):
    prompt = build_system_prompt(workspace_root=tmp_path, tools=None)
    assert "- (no tools available)" in prompt
    assert estimate_tokens(prompt) < SYSTEM_PROMPT_MAX_TOKENS


def test_build_system_prompt_custom_guidelines(tmp_path: Path):
    custom = ["Do not use emojis.", "Strictly format code as Python."]
    prompt = build_system_prompt(
        workspace_root=tmp_path,
        tools=[DummyEchoTool()],
        custom_guidelines=custom,
    )
    assert "- Do not use emojis." in prompt
    assert "- Strictly format code as Python." in prompt
    assert "- dummy_echo: Echo test input." in prompt
    assert estimate_tokens(prompt) < SYSTEM_PROMPT_MAX_TOKENS


def test_agent_build_system_prompt_integration(tmp_path: Path):
    guard = WorkspaceGuard(tmp_path)
    registry = create_default_registry(guard=guard)
    policy = PermissionPolicy()
    executor = ToolExecutor(registry=registry, policy=policy, guard=guard)
    provider = FakeProvider(responses=["Done."])

    agent = Agent(provider=provider, executor=executor, workspace_root=tmp_path)
    prompt = agent.build_system_prompt()

    assert "You are Butter" in prompt
    assert "list_files:" in prompt
    assert estimate_tokens(prompt) < SYSTEM_PROMPT_MAX_TOKENS

    # Test override
    agent.config.system_prompt_override = "Custom override system prompt"
    assert agent.build_system_prompt() == "Custom override system prompt"


# ============================================================================
# Error Hints Table & Matching Tests
# ============================================================================


def test_find_error_hint_patterns():
    # Confinement
    hint = find_error_hint("Path confinement escape blocked: Target path escapes root")
    assert hint is not None
    assert "All paths must reside within the workspace root" in hint

    # Traversal
    hint = find_error_hint("Path traversal detected: resolves outside workspace")
    assert hint is not None
    assert "workspace root" in hint

    # Unknown tool
    hint = find_error_hint("Unknown tool 'fake_tool'. Available tools: ['list_files']")
    assert hint is not None
    assert "Choose a valid tool name" in hint

    # File not found
    hint = find_error_hint("File not found: 'missing.py'")
    assert hint is not None
    assert "Use 'list_files' to check directory contents" in hint

    # Directory not found
    hint = find_error_hint("Directory not found: 'missing_dir'")
    assert hint is not None
    assert "discover existing directories" in hint

    # Search path not found
    hint = find_error_hint("Search path not found: 'src/lib'")
    assert hint is not None
    assert "discover existing directories" in hint

    # Directory vs file mismatches
    hint = find_error_hint("Path is a directory, not a file: 'src'")
    assert hint is not None
    assert "Use 'list_files' to inspect directory contents" in hint

    hint = find_error_hint("Path is a file, not a directory: 'app.py'")
    assert hint is not None
    assert "Use 'read_file' to view file contents" in hint

    # Binary file
    hint = find_error_hint("Cannot read binary file 'logo.png'. read_file only supports text")
    assert hint is not None
    assert "Binary files cannot be read as text" in hint

    # Search patterns
    hint = find_error_hint("Missing required argument 'pattern'")
    assert hint is not None
    assert "Provide a non-empty string pattern" in hint

    hint = find_error_hint("Invalid regular expression '[a-z': missing ]")
    assert hint is not None
    assert "regex=false" in hint

    # Schema errors
    hint = find_error_hint("Schema validation error for tool 'read_file': missing 'path'")
    assert hint is not None
    assert "Verify parameter names and types" in hint

    hint = find_error_hint("Missing required property: 'path'")
    assert hint is not None
    assert "Provide all required arguments" in hint

    # Permission denied
    hint = find_error_hint("Permission denied for tool 'write_file': risk level WRITE denied")
    assert hint is not None
    assert "This operation was denied by policy" in hint

    # Crash
    hint = find_error_hint("Tool execution failed for 'read_file': OSError: disk failure")
    assert hint is not None
    assert "The tool encountered an unexpected error" in hint


def test_find_error_hint_non_regex_rule():
    rule = ErrorHintRule(pattern="Exact literal match", hint="Literal match hint", is_regex=False)
    assert (
        find_error_hint("Some Exact literal match happened", rules=(rule,))
        == "Literal match hint"
    )
    assert find_error_hint("Different message", rules=(rule,)) is None


def test_inject_error_hint_behavior():
    # Successful result: untouched
    ok_res = ToolResult(ok=True, output="All good")
    res = inject_error_hint(ok_res)
    assert res.output == "All good"

    # Already has hint: untouched
    already_hinted = ToolResult(ok=False, output="File not found: 'foo'\nHint: Existing hint")
    res = inject_error_hint(already_hinted)
    assert res.output == "File not found: 'foo'\nHint: Existing hint"

    # Failed result without hint: appends hint
    failed_res = ToolResult(ok=False, output="File not found: 'foo.txt'")
    res = inject_error_hint(failed_res)
    assert "File not found: 'foo.txt'" in res.output
    assert "\nHint: Use 'list_files'" in res.output

    # Unmatched failure: gets default fallback hint
    unmatched_res = ToolResult(ok=False, output="Something weird went wrong")
    res = inject_error_hint(unmatched_res)
    assert "Hint: Verify tool arguments against schema" in res.output


# ============================================================================
# ToolExecutor Integration Tests
# ============================================================================


def test_executor_injects_hint_on_unknown_tool(tmp_path: Path):
    registry = ToolRegistry()
    policy = PermissionPolicy()
    executor = ToolExecutor(registry=registry, policy=policy, guard=WorkspaceGuard(tmp_path))
    result = executor.run(ToolCall(id="c1", name="non_existent", arguments={}))

    assert not result.ok
    assert "Unknown tool 'non_existent'" in result.output
    assert "Hint: Choose a valid tool name from the available tools list." in result.output


def test_executor_injects_hint_on_schema_error(tmp_path: Path):
    registry = ToolRegistry()
    registry.register(DummyEchoTool())
    policy = PermissionPolicy()
    executor = ToolExecutor(registry=registry, policy=policy, guard=WorkspaceGuard(tmp_path))
    # Missing required 'text' argument
    result = executor.run(ToolCall(id="c2", name="dummy_echo", arguments={}))

    assert not result.ok
    assert "Schema validation error" in result.output
    assert "Hint: " in result.output


def test_executor_injects_hint_on_confinement_escape(tmp_path: Path):
    guard = WorkspaceGuard(tmp_path)
    registry = create_default_registry(guard=guard)
    policy = PermissionPolicy()
    executor = ToolExecutor(registry=registry, policy=policy, guard=guard)

    result = executor.run(ToolCall(id="c3", name="read_file", arguments={"path": "../secret.txt"}))
    assert not result.ok
    assert "Path confinement escape blocked" in result.output
    assert "Hint: All paths must reside within the workspace root" in result.output


def test_executor_injects_hint_on_missing_file(tmp_path: Path):
    guard = WorkspaceGuard(tmp_path)
    registry = create_default_registry(guard=guard)
    policy = PermissionPolicy()
    executor = ToolExecutor(registry=registry, policy=policy, guard=guard)

    result = executor.run(
        ToolCall(id="c4", name="read_file", arguments={"path": "non_existent.py"})
    )
    assert not result.ok
    assert "File not found: 'non_existent.py'" in result.output
    assert "Hint: Use 'list_files' to check directory contents" in result.output


def test_executor_injects_hint_on_permission_denied(tmp_path: Path):
    registry = ToolRegistry()
    registry.register(DummyEchoTool())
    # Deny all policy
    policy = PermissionPolicy(allowed_risks=set())
    executor = ToolExecutor(registry=registry, policy=policy, guard=WorkspaceGuard(tmp_path))

    result = executor.run(ToolCall(id="c5", name="dummy_echo", arguments={"text": "hello"}))
    assert not result.ok
    assert "Permission denied for tool" in result.output
    assert "Hint: This operation was denied by policy" in result.output


def test_executor_injects_hint_on_tool_exception(tmp_path: Path):
    class CrashingTool(Tool):
        name = "crash_tool"
        description = "A tool that throws an unexpected error."
        description_short = "Crashes on execute."
        risk = Risk.READ
        parameters = {"type": "object", "properties": {}}

        def execute(self, args: dict, context=None) -> ToolResult:
            raise RuntimeError("Unexpected boom!")

    registry = ToolRegistry()
    registry.register(CrashingTool())
    policy = PermissionPolicy()
    executor = ToolExecutor(registry=registry, policy=policy, guard=WorkspaceGuard(tmp_path))

    result = executor.run(ToolCall(id="c6", name="crash_tool", arguments={}))
    assert not result.ok
    assert "Tool execution failed for 'crash_tool': RuntimeError: Unexpected boom!" in result.output
    assert "Hint: The tool encountered an unexpected error" in result.output
