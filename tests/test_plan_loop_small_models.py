"""Tests for Plan-loop small-model improvements (steps, dedup, exports, triage, outcome)."""

from __future__ import annotations

from pathlib import Path

from butter.agent.loop import Agent, AgentConfig
from butter.agent.profiles import (
    PlanStateTracker,
    build_fact_report,
    extract_exports,
    filter_plan_steps,
    triage_command_failure,
)
from butter.core import Message, ToolCall, ToolResult
from butter.permissions import PermissionEngine, WorkspaceGuard
from butter.providers.base import ChatResponse
from butter.tools.executor import ToolExecutor
from butter.tools.fs_write import WriteFileTool
from butter.tools.hints import inject_error_hint
from butter.tools.registry import ToolRegistry


def test_filter_plan_steps_drops_non_action_closers() -> None:
    raw = [
        "Create calc.py with add(a, b) and subtract(a, b)",
        "Create test_calc.py with unittest tests",
        "Run python -m pytest -q",
        "If all tests pass, your calculator is working correctly!",
        "Ensure everything works as expected.",
    ]
    kept = filter_plan_steps(raw)
    assert len(kept) == 3
    assert "If all tests pass" not in " ".join(kept)


def test_extract_exports_and_plan_state_budget(tmp_path: Path) -> None:
    py_f = tmp_path / "calc.py"
    py_f.write_text(
        "class Calc:\n    pass\n\ndef add(a, b):\n    return a + b\n\n"
        "def sub(a, b):\n    return a - b\n",
        encoding="utf-8",
    )
    js_f = tmp_path / "helper.ts"
    js_f.write_text(
        "export function mul(a: number, b: number) { return a * b; }\n",
        encoding="utf-8",
    )

    py_exp = extract_exports(py_f)
    js_exp = extract_exports(js_f)
    assert "class Calc" in py_exp
    assert "add(a,b)" in py_exp
    assert "mul(a,b)" in js_exp

    tracker = PlanStateTracker()
    tracker.record_write("calc.py", created=True, exports=py_exp)
    rendered = tracker.render(budget_tokens=200)
    assert "calc.py: class Calc, add(a,b), sub(a,b)" in rendered
    assert len(rendered) <= 200 * 3.5 + 40


def test_triage_command_failure_name_error_and_no_generic_schema_hint() -> None:
    tb = (
        "Exit code: 1\n"
        "FAILED test_calc.py::test_add\n"
        '  File "D:\\proj\\test_calc.py", line 5, in test_add\n'
        "    assert add(1, 2) == 3\n"
        "NameError: name 'add' is not defined\n"
    )
    triaged = triage_command_failure(tb)
    assert "NameError in test_calc.py:5: name 'add' is not defined" in triaged
    assert "First failing test: test_calc.py::test_add" in triaged
    assert "Check imports and spelling" in triaged

    # Generic schema hint should NOT be appended to a normal file/code error
    res = inject_error_hint(
        ToolResult(ok=False, output="Syntax error in foo.py"),
        tool_name="write_file",
    )
    assert "Verify tool arguments against schema" not in res.output


def test_repeated_identical_write_deduplicated_in_step(tmp_path: Path) -> None:
    class _RepeatWriteProvider:
        name = "fake"
        model = "fake"

        def __init__(self) -> None:
            self.calls = 0

        def chat(
            self,
            messages: list[Message],
            tools: list | None = None,
            **_kw: object,
        ) -> ChatResponse:
            self.calls += 1
            if self.calls in (1, 2):
                return ChatResponse(
                    message=Message(
                        role="assistant",
                        content="",
                        tool_calls=[
                            ToolCall(
                                id=f"w{self.calls}",
                                name="write_file",
                                arguments={"path": "a.py", "content": "x = 1\n"},
                            )
                        ],
                    ),
                    finish_reason="tool_calls",
                )
            return ChatResponse(
                message=Message(role="assistant", content="Done."),
                finish_reason="stop",
            )

    guard = WorkspaceGuard(tmp_path)
    reg = ToolRegistry()
    reg.register(WriteFileTool(guard))
    exe = ToolExecutor(registry=reg, policy=PermissionEngine(mode="trusted"), guard=guard)
    agent = Agent(provider=_RepeatWriteProvider(), executor=exe, config=AgentConfig(max_turns=4))  # type: ignore[arg-type]
    agent.run("Write a.py")
    tool_msgs = [m.content for m in agent.messages if m.role == "tool"]
    assert any("Already done; go to the next step" in t for t in tool_msgs)


def test_build_fact_report_outcome_and_contradiction_guard() -> None:
    rep = build_fact_report(
        goal="Build calculator and test it",
        steps=[("done", "Create calc.py"), ("done", "Run pytest")],
        files_changed=[{"path": "test_calc.py", "kind": "created", "added": 12, "removed": 0}],
        commands_run=[
            {
                "command": "python -m pytest -q",
                "exit_code": 1,
                "duration_s": 1.0,
                "output": "1 failed",
            },
            {
                "command": "python -m pytest -q",
                "exit_code": 0,
                "duration_s": 1.1,
                "output": "4 passed in 0.03s",
            },
        ],
        failures=[{"tool": "run_command", "reason": "Exit code: 1"}],
        file_write_counts={"test_calc.py": 3},
        model_summary="The tests failed with NameError.",
    )
    assert "### Outcome" in rep
    assert "Command/tests pass on the last run (4 passed)." in rep
    assert "Earlier: 1 failed run, 3 writes of test_calc.py." in rep
    assert "The tests failed with NameError." not in rep


def test_needs_plan_skips_greetings_and_questions() -> None:
    from butter.agent.profiles import needs_plan

    assert needs_plan("Say hello and tell me which tools you can use.") is False
    assert needs_plan("hi") is False
    assert needs_plan("Explain how Python dicts work?") is False
    assert needs_plan("Create calc.py with add(a, b)") is True
    assert needs_plan("Run pytest on tests/") is True


def test_planner_prompt_has_no_stale_example_and_supports_no_plan() -> None:
    cli_src = (Path(__file__).resolve().parents[1] / "src" / "butter" / "cli.py").read_text(
        encoding="utf-8"
    )
    assert "Create string_ops.py with reverse_str" not in cli_src
    assert "NO_PLAN_NEEDED" in cli_src


def test_filter_plan_steps_drops_code_only_and_detects_missing_verify() -> None:
    from butter.agent.profiles import filter_plan_steps, plan_missing_verify_step

    steps = filter_plan_steps([
        "Create calc.py with add(a, b)",
        "Write `print(5/0)`",
        "Run pytest on tests/",
    ])
    assert steps == ["Create calc.py with add(a, b)", "Run pytest on tests/"]
    assert plan_missing_verify_step("Create calc.py and run pytest", ["Create calc.py"]) is True
    assert plan_missing_verify_step("Create calc.py and run pytest", steps) is False


def test_plan_scope_guard_blocks_unrelated_existing_file(tmp_path: Path) -> None:
    from butter.agent.loop import Agent, AgentConfig
    from butter.core import Message, ToolCall
    from butter.permissions import PermissionEngine
    from butter.permissions.guard import WorkspaceGuard
    from butter.providers.base import ChatResponse
    from butter.tools.executor import ToolExecutor
    from butter.tools.fs_write import WriteFileTool
    from butter.tools.registry import ToolRegistry

    (tmp_path / "hello.py").write_text("print('hi')\n", encoding="utf-8")

    class _ScopeProvider:
        name = "fake"
        model = "fake"

        def __init__(self) -> None:
            self.n = 0

        def chat(self, messages, tools=None, **kwargs):
            self.n += 1
            if self.n == 1:
                return ChatResponse(
                    message=Message(
                        role="assistant",
                        content="",
                        tool_calls=[
                            ToolCall(
                                id="1",
                                name="write_file",
                                arguments={"path": "hello.py", "content": "x = 1\n"},
                            ),
                            ToolCall(
                                id="2",
                                name="write_file",
                                arguments={"path": "new_file.py", "content": "y = 2\n"},
                            ),
                        ],
                    )
                )
            return ChatResponse(message=Message(role="assistant", content="Done."))

    guard = WorkspaceGuard(tmp_path)
    reg = ToolRegistry()
    reg.register(WriteFileTool(guard))
    exe = ToolExecutor(registry=reg, policy=PermissionEngine(mode="trusted"), guard=guard)
    cfg = AgentConfig(max_turns=4, allowed_existing_write_files={"broken.py"})
    agent = Agent(provider=_ScopeProvider(), executor=exe, config=cfg)  # type: ignore[arg-type]
    agent.run("Fix broken.py")
    tool_msgs = [m.content for m in agent.messages if m.role == "tool"]
    assert any("This step is for broken.py; hello.py was not part of it." in t for t in tool_msgs)
    assert (tmp_path / "hello.py").read_text(encoding="utf-8") == "print('hi')\n"
    assert (tmp_path / "new_file.py").exists()


def test_web_search_ranks_official_above_social() -> None:
    from butter.search_backend import SearchResult
    from butter.tools.web_search import WebSearchTool

    class _FakeSearchBackend:
        def search(self, query: str, max_results: int = 5) -> list[SearchResult]:
            return [
                SearchResult(
                    title="Quora answer",
                    url="https://www.quora.com/what-is-python",
                    snippet="old",
                ),
                SearchResult(
                    title="Python Docs",
                    url="https://docs.python.org/3/",
                    snippet="official 2026-01-01",
                ),
            ]

    tool = WebSearchTool(backend=_FakeSearchBackend())  # type: ignore[arg-type]
    res = tool.execute({"query": "python docs"})
    assert res.ok
    assert res.output.index("docs.python.org") < res.output.index("quora.com")
    assert "[docs.python.org · 2026-01-01]" in res.output


def test_memory_recall_limit_and_web_save_block(tmp_path: Path) -> None:
    from butter.agent.loop import Agent, AgentConfig
    from butter.core import Message, ToolCall
    from butter.memory.store import MarkdownMemoryStore
    from butter.permissions import PermissionEngine
    from butter.permissions.guard import WorkspaceGuard
    from butter.providers.base import ChatResponse
    from butter.search_backend import SearchResult
    from butter.tools.executor import ToolExecutor
    from butter.tools.memory import MemoryTool
    from butter.tools.registry import ToolRegistry
    from butter.tools.web_search import WebSearchTool

    class _FakeSearchBackend:
        def search(self, query: str, max_results: int = 5) -> list[SearchResult]:
            return [SearchResult(title="Py", url="https://python.org", snippet="3.13")]

    class _MemProvider:
        name = "fake"
        model = "fake"

        def __init__(self) -> None:
            self.n = 0

        def chat(self, messages, tools=None, **kwargs):
            self.n += 1
            if self.n == 1:
                return ChatResponse(
                    message=Message(
                        role="assistant",
                        content="",
                        tool_calls=[
                            ToolCall(
                                id="1",
                                name="memory",
                                arguments={"operation": "recall", "query": "py"},
                            ),
                            ToolCall(
                                id="2",
                                name="memory",
                                arguments={"operation": "recall", "query": "py"},
                            ),
                            ToolCall(
                                id="3",
                                name="web_search",
                                arguments={"query": "python"},
                            ),
                        ],
                    )
                )
            if self.n == 2:
                return ChatResponse(
                    message=Message(
                        role="assistant",
                        content="",
                        tool_calls=[
                            ToolCall(
                                id="4",
                                name="memory",
                                arguments={
                                    "operation": "remember",
                                    "text": "Python 3.13 is latest.",
                                },
                            ),
                        ],
                    )
                )
            return ChatResponse(message=Message(role="assistant", content="Done."))

    ws = WebSearchTool(backend=_FakeSearchBackend())  # type: ignore[arg-type]
    store = MarkdownMemoryStore(tmp_path)
    reg = ToolRegistry()
    reg.register(MemoryTool(store))
    reg.register(ws)
    guard = WorkspaceGuard(tmp_path)
    exe = ToolExecutor(
        registry=reg,
        policy=PermissionEngine(mode="trusted"),
        guard=guard,
        prompt_fn=lambda _req: "y",
    )
    agent = Agent(provider=_MemProvider(), executor=exe, config=AgentConfig(max_turns=5))  # type: ignore[arg-type]
    agent.run("What is the latest python version?")
    tool_msgs = [m.content for m in agent.messages if m.role == "tool"]
    assert any("Only one memory recall is allowed per turn" in t for t in tool_msgs)
    assert any("Do not save web-derived facts to memory automatically" in t for t in tool_msgs)


def test_refusal_nudge_after_tool_results(tmp_path: Path) -> None:
    from butter.agent.loop import Agent, AgentConfig
    from butter.core import Message, ToolCall
    from butter.permissions import PermissionEngine
    from butter.permissions.guard import WorkspaceGuard
    from butter.providers.base import ChatResponse
    from butter.tools.executor import ToolExecutor
    from butter.tools.read_tools import ListFilesTool
    from butter.tools.registry import ToolRegistry

    class _RefusalProvider:
        name = "fake"
        model = "fake"

        def __init__(self) -> None:
            self.n = 0

        def chat(self, messages, tools=None, **kwargs):
            self.n += 1
            if self.n == 1:
                return ChatResponse(
                    message=Message(
                        role="assistant",
                        content="",
                        tool_calls=[
                            ToolCall(id="1", name="list_files", arguments={"path": "."})
                        ],
                    )
                )
            if self.n == 2:
                return ChatResponse(
                    message=Message(
                        role="assistant",
                        content="I apologize, but I'm not able to assist with that.",
                    )
                )
            return ChatResponse(
                message=Message(role="assistant", content="Here are the files from list_files.")
            )

    guard = WorkspaceGuard(tmp_path)
    reg = ToolRegistry()
    reg.register(ListFilesTool(guard))
    exe = ToolExecutor(registry=reg, policy=PermissionEngine(mode="trusted"), guard=guard)
    agent = Agent(provider=_RefusalProvider(), executor=exe, config=AgentConfig(max_turns=5))  # type: ignore[arg-type]
    out = agent.run("List files")
    assert "Here are the files" in out.text
    assert any(
        m.role == "user"
        and "Use the tool results above to answer the user's question" in m.content
        for m in agent.messages
    )


def test_serve_state_resets_turn_tracking_on_start_task(tmp_path: Path, monkeypatch) -> None:
    from types import SimpleNamespace

    from butter.serve import ServeState
    from butter.ui.events import EventBus

    fake_agent = SimpleNamespace(
        workspace_root=tmp_path,
        event_bus=EventBus(),
        executor=SimpleNamespace(
            guard=None,
            policy=SimpleNamespace(mode="trusted"),
            prompt_fn=None,
        ),
    )
    st = ServeState(fake_agent, task_runner=lambda *a, **kw: None)
    st._turn_changed_files = ["old.py"]
    st._turn_tool_names = ["write_file"]
    monkeypatch.setattr(st, "_run_task", lambda *a, **kw: None) if False else None
    st.start_task(prompt="hi")
    assert st._turn_changed_files == []
    assert st._turn_tool_names == []


def test_filter_plan_steps_keeps_backticked_targets_and_commands() -> None:
    from butter.agent.profiles import filter_plan_steps

    steps = filter_plan_steps([
        "Run `python -m unittest`",
        "Create `calc.py` with add and subtract",
        "Run `pytest -q`",
        "If all tests pass, your calculator works",
    ])
    assert steps == [
        "Run `python -m unittest`",
        "Create `calc.py` with add and subtract",
        "Run `pytest -q`",
    ]


def test_plan_scope_guard_allows_earlier_or_traceback_file_but_refuses_unrelated(
    tmp_path: Path,
) -> None:
    from butter.agent.loop import Agent, AgentConfig
    from butter.core import Message, ToolCall
    from butter.permissions import PermissionEngine
    from butter.permissions.guard import WorkspaceGuard
    from butter.providers.base import ChatResponse
    from butter.tools.executor import ToolExecutor
    from butter.tools.fs_write import WriteFileTool
    from butter.tools.registry import ToolRegistry

    (tmp_path / "hello.py").write_text("print('hi')\n", encoding="utf-8")
    (tmp_path / "calc.py").write_text("def add(a, b): return a - b\n", encoding="utf-8")
    (tmp_path / "test_calc.py").write_text("from calc import add\n", encoding="utf-8")

    class _FixProvider:
        name = "fake"
        model = "fake"

        def __init__(self) -> None:
            self.n = 0

        def chat(self, messages, tools=None, **kwargs):
            self.n += 1
            if self.n == 1:
                return ChatResponse(
                    message=Message(
                        role="assistant",
                        content="",
                        tool_calls=[
                            ToolCall(
                                id="1",
                                name="run_command",
                                arguments={
                                    "command": "python -c \"raise AssertionError('calc.py')\""
                                },
                            ),
                        ],
                    )
                )
            if self.n == 2:
                return ChatResponse(
                    message=Message(
                        role="assistant",
                        content="",
                        tool_calls=[
                            ToolCall(
                                id="2",
                                name="write_file",
                                arguments={
                                    "path": "calc.py",
                                    "content": "def add(a, b): return a + b\n",
                                },
                            ),
                            ToolCall(
                                id="3",
                                name="write_file",
                                arguments={"path": "hello.py", "content": "x = 1\n"},
                            ),
                        ],
                    )
                )
            return ChatResponse(message=Message(role="assistant", content="Done."))

    from butter.tools.shell import RunCommandTool

    guard = WorkspaceGuard(tmp_path)
    reg = ToolRegistry()
    reg.register(WriteFileTool(guard))
    reg.register(RunCommandTool(guard))
    exe = ToolExecutor(
        registry=reg,
        policy=PermissionEngine(mode="trusted"),
        guard=guard,
        prompt_fn=lambda _req: "y",
    )
    cfg = AgentConfig(max_turns=5, allowed_existing_write_files={"test_calc.py"})
    agent = Agent(provider=_FixProvider(), executor=exe, config=cfg)  # type: ignore[arg-type]
    agent.run("Fix the failing test in test_calc.py")
    tool_msgs = [m.content for m in agent.messages if m.role == "tool"]
    assert "return a + b" in (tmp_path / "calc.py").read_text(encoding="utf-8")
    assert any(
        "This step is for test_calc.py; hello.py was not part of it." in t
        for t in tool_msgs
    )
    assert (tmp_path / "hello.py").read_text(encoding="utf-8") == "print('hi')\n"


def test_summary_contradiction_rejects_unlogged_file_command_and_exit_code() -> None:
    from butter.agent.profiles import _summary_contradicts_facts

    files = [{"path": "calc.py", "kind": "created", "added": 5, "removed": 0}]
    cmds = [{"command": "python -m unittest", "exit_code": 0, "duration_s": 0.1, "output": "OK"}]

    # Unlogged file (even if mentioned in goal) is rejected
    assert _summary_contradicts_facts(
        "Created calc.py and test_calc.py.",
        goal="Create calc.py and test_calc.py",
        files_changed=files,
        commands_run=cmds,
    ) is True

    # Unlogged command is rejected
    assert _summary_contradicts_facts(
        "Created calc.py and ran pytest.",
        goal="Create calc.py",
        files_changed=files,
        commands_run=cmds,
    ) is True

    # Contradicting last exit code is rejected
    assert _summary_contradicts_facts(
        "Created calc.py, but the tests failed.",
        goal="Create calc.py",
        files_changed=files,
        commands_run=cmds,
    ) is True

    # Accurate summary is accepted
    assert _summary_contradicts_facts(
        "Created calc.py and ran python -m unittest; all tests passed.",
        goal="Create calc.py",
        files_changed=files,
        commands_run=cmds,
    ) is False


def test_ollama_timeout_raises_provider_unavailable(monkeypatch) -> None:
    import pytest

    from butter.core import Message
    from butter.providers.base import ProviderUnavailable
    from butter.providers.ollama import OllamaProvider

    p = OllamaProvider(model="qwen2.5-coder:7b")

    def _raise_timeout(*_a, **_kw):
        raise TimeoutError("timed out")

    monkeypatch.setattr("urllib.request.urlopen", _raise_timeout)
    with pytest.raises(ProviderUnavailable, match="timed out"):
        p.chat([Message(role="user", content="hi")])


def test_ollama_urlopen_uses_full_timeout_not_connect_timeout(monkeypatch) -> None:
    from io import BytesIO

    from butter.core import Message
    from butter.providers.ollama import OllamaProvider

    seen_timeouts: list[float] = []

    class _FakeResp(BytesIO):
        def __enter__(self):
            return self

        def __exit__(self, *_a):
            return False

    def _fake_urlopen(_req, timeout=None):
        seen_timeouts.append(float(timeout))
        return _FakeResp(
            b'{"message":{"role":"assistant","content":"hi"},"done":true,"done_reason":"stop"}\n'
        )

    p = OllamaProvider(model="qwen2.5-coder:7b", timeout=120.0, connect_timeout=10.0)
    monkeypatch.setattr("urllib.request.urlopen", _fake_urlopen)
    p.chat([Message(role="user", content="hi")])
    assert seen_timeouts and seen_timeouts[0] >= 120.0






