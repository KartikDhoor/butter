"""Table-driven unit tests for PermissionEngine (Part 2 Section 7 & Part 3 Section 10)."""

from __future__ import annotations

from typing import Any

import pytest

from butter.core import Decision, Risk, ToolResult
from butter.permissions.engine import (
    NeedsAsk,
    PermissionContext,
    PermissionEngine,
    PermissionMode,
)
from butter.tools.base import Tool


class _DummyTool(Tool):
    """Configurable dummy tool for permission matrix testing."""

    def __init__(self, name: str, risk: Risk, custom_preview: str | None = None) -> None:
        self.name = name
        self.description = f"Dummy {name}"
        self.description_short = f"Dummy {name}"
        self.risk = risk
        self.parameters = {"type": "object", "properties": {}}
        self._custom_preview = custom_preview

    def execute(self, args: dict[str, Any], context: Any = None) -> ToolResult:
        return ToolResult(ok=True, output="ok")


class _PreviewTool(_DummyTool):
    """Dummy tool implementing a custom preview(args) hook."""

    def preview(self, args: dict[str, Any]) -> str:
        return self._custom_preview or f"PREVIEW:{self.name}"


# ---------------------------------------------------------------------------
# Part 2 Section 7.1 & 7.3 Mode x Risk Matrix
# ---------------------------------------------------------------------------

MATRIX_CASES: list[tuple[PermissionMode, Risk, str, dict[str, Any], str]] = [
    # ask mode (default)
    ("ask", Risk.READ, "read_file", {"path": "README.md"}, "allow"),
    ("ask", Risk.WRITE, "write_file", {"path": "app.py"}, "ask"),
    ("ask", Risk.EXEC, "run_command", {"command": "echo hi"}, "ask"),
    ("ask", Risk.NETWORK, "fetch_url", {"url": "https://example.com"}, "ask"),
    ("ask", Risk.NETWORK, "web_search", {"query": "butter"}, "ask"),
    ("ask", Risk.MCP, "mcp_tool", {"x": 1}, "ask"),
    # plan mode
    ("plan", Risk.READ, "read_file", {"path": "README.md"}, "allow"),
    ("plan", Risk.WRITE, "write_file", {"path": "app.py"}, "block"),
    ("plan", Risk.EXEC, "run_command", {"command": "echo hi"}, "block"),
    ("plan", Risk.NETWORK, "fetch_url", {"url": "https://example.com"}, "block"),
    ("plan", Risk.MCP, "mcp_tool", {"x": 1}, "block"),
    # trusted mode
    ("trusted", Risk.READ, "read_file", {"path": "README.md"}, "allow"),
    ("trusted", Risk.WRITE, "write_file", {"path": "app.py"}, "allow"),
    ("trusted", Risk.EXEC, "run_command", {"command": "echo hi"}, "ask"),
    ("trusted", Risk.NETWORK, "fetch_url", {"url": "https://example.com"}, "ask"),
    ("trusted", Risk.MCP, "mcp_tool", {"x": 1}, "ask"),
    # locked mode (everything asks)
    ("locked", Risk.READ, "read_file", {"path": "README.md"}, "ask"),
    ("locked", Risk.WRITE, "write_file", {"path": "app.py"}, "ask"),
    ("locked", Risk.EXEC, "run_command", {"command": "echo hi"}, "ask"),
    ("locked", Risk.NETWORK, "fetch_url", {"url": "https://example.com"}, "ask"),
    ("locked", Risk.MCP, "mcp_tool", {"x": 1}, "ask"),
]


@pytest.mark.parametrize("mode,risk,tool_name,args,expected", MATRIX_CASES)
def test_permission_matrix_all_modes_and_risks(
    mode: PermissionMode,
    risk: Risk,
    tool_name: str,
    args: dict[str, Any],
    expected: str,
) -> None:
    engine = PermissionEngine(mode=mode)
    tool = _DummyTool(name=tool_name, risk=risk)
    outcome = engine.decide(tool, args)

    if expected == "allow":
        assert isinstance(outcome, Decision)
        assert outcome.allowed is True
    elif expected == "block":
        assert isinstance(outcome, Decision)
        assert outcome.allowed is False
    else:
        assert isinstance(outcome, NeedsAsk)
        assert outcome.tool_name == tool_name
        assert outcome.risk == risk


# ---------------------------------------------------------------------------
# Decision Order: Hard Blocks -> Mode -> Sensitive -> Network -> Standing -> Grants
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "ctx,expected_substr",
    [
        (PermissionContext(path_outside_workspace="/etc/passwd"), "outside workspace"),
        (PermissionContext(denylist_reason="rm -rf /"), "denylist"),
        (PermissionContext(blocked_address="127.0.0.1"), "Blocked address"),
    ],
)
def test_hard_blocks_win_over_trusted_mode_and_grants(
    ctx: PermissionContext, expected_substr: str
) -> None:
    engine = PermissionEngine(mode="trusted")
    tool = _DummyTool("write_file", Risk.WRITE)
    engine.record("a", tool)

    outcome = engine.decide(tool, {"path": "ok.py"}, ctx=ctx)
    assert isinstance(outcome, Decision)
    assert outcome.allowed is False
    assert expected_substr in outcome.reason


@pytest.mark.parametrize(
    "args",
    [
        {"path": ".env"},
        {"path": "./.env"},
        {"path": "config/.env.production"},
        {"path": "certs/server.pem"},
        {"path": "keys/private.key"},
        {"path": ".ssh/id_rsa"},
        {"path": ".git/config"},
        {"path": ".butter/config.toml"},
        {"file": ["README.md", ".env"]},
    ],
)
def test_sensitive_files_force_prompt_with_warning_no_always_option(
    args: dict[str, Any],
) -> None:
    engine = PermissionEngine(mode="trusted")
    read_tool = _DummyTool("read_file", Risk.READ)
    engine.record("a", read_tool)

    outcome = engine.decide(read_tool, args)
    assert isinstance(outcome, NeedsAsk)
    assert outcome.warning is not None
    assert "Sensitive file" in outcome.warning
    assert "a" not in outcome.options


def test_sensitive_paths_from_context_also_force_prompt() -> None:
    engine = PermissionEngine(mode="trusted")
    read_tool = _DummyTool("read_file", Risk.READ)
    outcome = engine.decide(
        read_tool,
        {"path": "safe.txt"},
        ctx=PermissionContext(sensitive_paths=("custom_secret.txt",)),
    )
    assert isinstance(outcome, NeedsAsk)
    assert outcome.warning is not None
    assert "custom_secret.txt" in outcome.warning


def test_sensitive_file_ignored_when_disabled() -> None:
    engine = PermissionEngine(mode="ask", block_sensitive_files=False)
    read_tool = _DummyTool("read_file", Risk.READ)
    outcome = engine.decide(read_tool, {"path": ".env"})
    assert isinstance(outcome, Decision)
    assert outcome.allowed is True


def test_extract_candidate_paths_ignores_non_path_and_non_str_items() -> None:
    engine = PermissionEngine(mode="ask")
    tool = _DummyTool("read_file", Risk.READ)
    outcome = engine.decide(tool, {"other": ".env", "path": 42, "file": [123, "README.md"]})
    assert isinstance(outcome, Decision)
    assert outcome.allowed is True


def test_network_domain_grants_for_fetch_url_only() -> None:
    engine = PermissionEngine(mode="ask")
    fetch_tool = _DummyTool("fetch_url", Risk.NETWORK)
    search_tool = _DummyTool("web_search", Risk.NETWORK)

    # First fetch_url asks with 'a' option and extracted domain
    ask1 = engine.decide(fetch_tool, {"url": "https://Docs.Python.org/3/"})
    assert isinstance(ask1, NeedsAsk)
    assert ask1.domain == "docs.python.org:443"
    assert "a" in ask1.options

    # Grant domain
    rec = engine.record("a", fetch_tool, domain=ask1.domain)
    assert rec.allowed is True
    assert rec.remember is True

    # Same domain auto-allowed; different domain still asks
    assert isinstance(engine.decide(fetch_tool, {"url": "https://docs.python.org/faq"}), Decision)
    assert isinstance(engine.decide(fetch_tool, {"url": "https://evil.example.com"}), NeedsAsk)

    # Invalid URL has domain=None and no 'a' option
    ask_bad = engine.decide(fetch_tool, {"url": "not-a-url"})
    assert isinstance(ask_bad, NeedsAsk)
    assert ask_bad.domain is None
    assert "a" not in ask_bad.options

    # web_search never gets blanket grant
    ask_search = engine.decide(search_tool, {"query": "butter"})
    assert isinstance(ask_search, NeedsAsk)
    assert "a" not in ask_search.options
    rec_search = engine.record("a", search_tool)
    assert rec_search.allowed is True
    assert rec_search.remember is False


def test_standing_command_prefixes_for_exec() -> None:
    engine = PermissionEngine(mode="ask", allowed_command_prefixes=("pytest", "git status"))
    exec_tool = _DummyTool("run_command", Risk.EXEC)

    d1 = engine.decide(exec_tool, {"command": "pytest"})
    assert isinstance(d1, Decision) and d1.allowed is True and "standing-rule" in d1.reason

    d2 = engine.decide(exec_tool, {"command": "pytest -q tests/"})
    assert isinstance(d2, Decision) and d2.allowed is True

    # Must not match partial prefix like pytest_evil
    d3 = engine.decide(exec_tool, {"command": "pytest_evil"})
    assert isinstance(d3, NeedsAsk)

    # Empty prefixes never auto-allow
    engine_no_prefix = PermissionEngine(mode="ask", allowed_command_prefixes=("  ",))
    assert isinstance(engine_no_prefix.decide(exec_tool, {"command": "pytest"}), NeedsAsk)


def test_session_grants_per_tool_and_clear_grants() -> None:
    engine = PermissionEngine(mode="ask")
    edit_tool = _DummyTool("edit_file", Risk.WRITE)
    exec_tool = _DummyTool("run_command", Risk.EXEC)

    assert isinstance(engine.decide(edit_tool, {"path": "a.py"}), NeedsAsk)
    rec = engine.record("a", edit_tool)
    assert rec.allowed is True and rec.remember is True

    d_edit = engine.decide(edit_tool, {"path": "b.py"})
    assert isinstance(d_edit, Decision) and d_edit.allowed is True
    assert isinstance(engine.decide(exec_tool, {"command": "ls"}), NeedsAsk)

    engine.clear_grants()
    assert isinstance(engine.decide(edit_tool, {"path": "b.py"}), NeedsAsk)


def test_record_choices_and_validation() -> None:
    engine = PermissionEngine()
    tool = _DummyTool("write_file", Risk.WRITE)

    d_y = engine.record("y", tool)
    assert d_y.allowed is True and d_y.remember is False

    d_n = engine.record("n", tool)
    assert d_n.allowed is False and "denied" in d_n.reason

    d_x = engine.record("x", tool)
    assert d_x.allowed is False and "stop task" in d_x.reason

    with pytest.raises(ValueError, match="Invalid prompt choice"):
        engine.record("z", tool)  # type: ignore[arg-type]


def test_mode_switching_and_filter_tools() -> None:
    engine = PermissionEngine(mode="ask")
    tools = [
        _DummyTool("read_file", Risk.READ),
        _DummyTool("write_file", Risk.WRITE),
        _DummyTool("run_command", Risk.EXEC),
    ]

    assert len(engine.filter_tools(tools)) == 3

    engine.set_mode("plan")
    filtered = engine.filter_tools(tools)
    assert [t.name for t in filtered] == ["read_file"]

    with pytest.raises(ValueError, match="Invalid permission mode"):
        engine.set_mode("unsafe")  # type: ignore[arg-type]


def test_custom_preview_hook_is_used() -> None:
    engine = PermissionEngine(mode="ask")
    tool = _PreviewTool("write_file", Risk.WRITE, custom_preview="DIFF: +hello")
    outcome = engine.decide(tool, {"path": "x.py"})
    assert isinstance(outcome, NeedsAsk)
    assert outcome.preview == "DIFF: +hello"
