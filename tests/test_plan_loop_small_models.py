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


def test_grounding_check_nudges_once_when_file_not_read(tmp_path: Path) -> None:
    from butter.agent.loop import Agent, AgentConfig
    from butter.core import Message, ToolCall
    from butter.permissions import PermissionEngine
    from butter.permissions.guard import WorkspaceGuard
    from butter.providers.base import ChatResponse
    from butter.tools.executor import ToolExecutor
    from butter.tools.read_tools import ReadFileTool
    from butter.tools.registry import ToolRegistry

    (tmp_path / "calc.py").write_text("def real_add(a, b):\n    return a + b\n", encoding="utf-8")

    class _HallucinateProvider:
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
                        content="In calc.py:\n```python\ndef fake_fn(): pass\n```",
                    )
                )
            if self.n == 2:
                return ChatResponse(
                    message=Message(
                        role="assistant",
                        content="",
                        tool_calls=[
                            ToolCall(
                                id="1",
                                name="read_file",
                                arguments={"path": "calc.py"},
                            )
                        ],
                    )
                )
            return ChatResponse(
                message=Message(role="assistant", content="calc.py defines `real_add(a, b)`.")
            )

    guard = WorkspaceGuard(tmp_path)
    reg = ToolRegistry()
    reg.register(ReadFileTool(guard))
    exe = ToolExecutor(registry=reg, policy=PermissionEngine(mode="trusted"), guard=guard)
    agent = Agent(provider=_HallucinateProvider(), executor=exe, config=AgentConfig(max_turns=5))  # type: ignore[arg-type]
    res = agent.run("What does calc.py do?")
    assert "real_add" in res.text
    assert any(
        m.role == "user" and "You have not read calc.py. Call read_file first." in m.content
        for m in agent.messages
    )


def test_broad_question_and_same_behaviour_cli_and_serve(tmp_path: Path) -> None:

    from butter.agent.loop import Agent, AgentConfig
    from butter.core import Message
    from butter.permissions import PermissionEngine
    from butter.permissions.guard import WorkspaceGuard
    from butter.providers.base import ChatResponse
    from butter.serve import ServeState
    from butter.tools.executor import ToolExecutor
    from butter.tools.read_tools import ListFilesTool, ReadFileTool
    from butter.tools.registry import ToolRegistry
    from butter.ui.events import EventBus

    (tmp_path / "calc.py").write_text("def real_add(a, b):\n    return a + b\n", encoding="utf-8")
    (tmp_path / "greet.py").write_text("def say_hi():\n    return 'hi'\n", encoding="utf-8")

    class _EchoSnapshotProvider:
        name = "ollama"
        model = "qwen2.5-coder:7b"

        def chat(self, messages, tools=None, **kwargs):
            joined = "\n".join(m.content for m in messages)
            assert "calc.py" in joined and "real_add" in joined
            assert "greet.py" in joined and "say_hi" in joined
            return ChatResponse(
                message=Message(
                    role="assistant",
                    content="Workspace has calc.py (real_add) and greet.py (say_hi).",
                )
            )

    guard = WorkspaceGuard(tmp_path)
    reg = ToolRegistry()
    reg.register(ListFilesTool(guard))
    reg.register(ReadFileTool(guard))
    exe = ToolExecutor(registry=reg, policy=PermissionEngine(mode="trusted"), guard=guard)

    # CLI / Agent path
    agent_cli = Agent(
        provider=_EchoSnapshotProvider(),  # type: ignore[arg-type]
        executor=exe,
        config=AgentConfig(max_turns=3),
    )
    cli_res = agent_cli.run("What is in this workspace?")
    assert "calc.py" in cli_res.text and "real_add" in cli_res.text
    assert "greet.py" in cli_res.text and "say_hi" in cli_res.text

    # ServeState path
    agent_srv = Agent(
        provider=_EchoSnapshotProvider(),  # type: ignore[arg-type]
        executor=exe,
        config=AgentConfig(max_turns=3),
    )
    agent_srv.event_bus = EventBus()
    st = ServeState(agent_srv)
    srv_res = st.agent.run("What is in this workspace?")
    assert "calc.py" in srv_res.text and "real_add" in srv_res.text
    assert "greet.py" in srv_res.text and "say_hi" in srv_res.text


def test_internal_butter_folder_excluded_from_all_tools_and_at_search(tmp_path: Path) -> None:
    from types import SimpleNamespace

    from butter.agent.profiles import build_repo_map
    from butter.permissions.guard import WorkspaceGuard
    from butter.serve import ServeState
    from butter.tools.outline import FileOutlineTool
    from butter.tools.read_tools import ListFilesTool, ReadFileTool, SearchFilesTool
    from butter.ui.events import EventBus

    (tmp_path / "app.py").write_text("def real_fn():\n    return 1\n", encoding="utf-8")
    bdir = tmp_path / ".butter" / "backups"
    bdir.mkdir(parents=True)
    (bdir / "app.py").write_text("def secret_backup_fn():\n    return 999\n", encoding="utf-8")

    guard = WorkspaceGuard(tmp_path)
    lf = ListFilesTool(guard).execute({"path": ".", "recursive": True})
    assert lf.ok and ".butter" not in lf.output

    sf = SearchFilesTool(guard).execute({"pattern": "secret_backup_fn", "path": "."})
    assert sf.ok and "No matches found" in sf.output

    rf = ReadFileTool(guard).execute({"path": ".butter/backups/app.py"})
    assert not rf.ok and "internal folder" in rf.output

    of = FileOutlineTool(guard).execute({"path": ".butter/backups/app.py"})
    assert not of.ok and "internal folder" in of.output

    rmap = build_repo_map(tmp_path)
    assert "secret_backup_fn" not in rmap and ".butter" not in rmap

    st = ServeState(
        SimpleNamespace(
            workspace_root=tmp_path,
            event_bus=EventBus(),
            executor=SimpleNamespace(
                guard=guard,
                policy=SimpleNamespace(mode="trusted"),
                prompt_fn=None,
            ),
        )
    )
    at_files = st.list_workspace_files(query="app")
    assert all(".butter" not in f for f in at_files)


def test_memory_blocks_file_facts_and_marks_existing_as_low_trust(tmp_path: Path) -> None:
    from butter.memory.store import MarkdownMemoryStore
    from butter.tools.memory import MemoryTool

    store = MarkdownMemoryStore(tmp_path)
    store.add("calc.py defines add(a, b) and subtract(a, b).", source="user")
    tool = MemoryTool(store)

    res_save = tool.execute({"operation": "remember", "text": "hello.py prints Hello world."})
    assert not res_save.ok
    assert "Do not store descriptions or contents of project files" in res_save.output

    res_rec = tool.execute({"operation": "recall", "query": "calc.py"})
    assert res_rec.ok
    assert "may be out of date; read the file" in res_rec.output


def test_resolve_model_profile_size_detection() -> None:
    from butter.agent.profiles import resolve_model_profile

    assert resolve_model_profile("ollama", "qwen2.5-coder:3b").tool_reliability == "low"
    assert resolve_model_profile("ollama", "qwen2.5-coder:1.5b").tool_reliability == "low"
    assert resolve_model_profile("ollama", "gemma3:1b").tool_reliability == "low"
    assert resolve_model_profile("ollama", "llama:2b").tool_reliability == "low"
    assert resolve_model_profile("ollama", "qwen2.5-coder:7b").tool_reliability == "medium"
    assert resolve_model_profile("ollama", "llama:13b").tool_reliability == "medium"
    assert resolve_model_profile("ollama", "llama:33b").tool_reliability == "medium"
    assert resolve_model_profile("ollama", "custom-local-model").tool_reliability == "medium"


def test_executor_scales_max_output_chars_by_model_window(tmp_path: Path) -> None:
    from butter.agent.loop import Agent, AgentConfig
    from butter.core import Message, ToolCall
    from butter.permissions import PermissionEngine
    from butter.permissions.guard import WorkspaceGuard
    from butter.providers.base import ChatResponse
    from butter.tools.executor import ToolExecutor
    from butter.tools.read_tools import ReadFileTool
    from butter.tools.registry import ToolRegistry

    (tmp_path / "big.txt").write_text("x\n" * 2500, encoding="utf-8")

    class _SmallWinProvider:
        name = "ollama"
        model = "qwen2.5-coder:3b"
        num_ctx = 6144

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
                                name="read_file",
                                arguments={"path": "big.txt", "start_line": 1, "end_line": 200},
                            )
                        ],
                    )
                )
            return ChatResponse(message=Message(role="assistant", content="Done."))

    guard = WorkspaceGuard(tmp_path)
    reg = ToolRegistry()
    reg.register(ReadFileTool(guard))
    exe = ToolExecutor(registry=reg, policy=PermissionEngine(mode="trusted"), guard=guard)
    agent = Agent(provider=_SmallWinProvider(), executor=exe, config=AgentConfig(max_turns=3))  # type: ignore[arg-type]
    agent.run("Read big.txt")
    tool_msgs = [m.content for m in agent.messages if m.role == "tool"]
    assert any("to 1500 chars]" in t and "start_line/end_line" in t for t in tool_msgs)


def test_ollama_num_predict_defaults_and_retries_on_length_tool_call(monkeypatch) -> None:
    import json
    from io import BytesIO

    from butter.core import Message
    from butter.providers.ollama import OllamaProvider

    assert OllamaProvider(model="qwen2.5-coder:3b", num_ctx=6144).num_predict == 1536
    assert OllamaProvider(model="qwen2.5-coder:7b", num_ctx=8192).num_predict is None
    assert (
        OllamaProvider(model="qwen2.5-coder:7b", num_ctx=8192, num_predict=512).num_predict
        == 512
    )

    seen_caps: list[int | None] = []
    deltas: list[str] = []

    class _FakeResp(BytesIO):
        def __enter__(self):
            return self

        def __exit__(self, *_a):
            return False

    def _fake_urlopen(req, timeout=None):
        body = json.loads(req.data.decode("utf-8"))
        seen_caps.append(body["options"].get("num_predict"))
        if len(seen_caps) == 1:
            return _FakeResp(
                b'{"message":{"role":"assistant","content":"","tool_calls":[{"function":'
                b'{"name":"write_file","arguments":{"path":"a.py","content":""}}}]},'
                b'"done":true,"done_reason":"length"}\n'
            )
        return _FakeResp(
            b'{"message":{"role":"assistant","content":"ok"},"done":true,"done_reason":"stop"}\n'
        )

    p = OllamaProvider(model="qwen2.5-coder:3b", num_ctx=6144)
    monkeypatch.setattr("urllib.request.urlopen", _fake_urlopen)
    dummy_tools = [
        {"type": "function", "function": {"name": "write_file", "description": "write"}}
    ]
    res = p.chat(
        [Message(role="user", content="hi")],
        tools=dummy_tools,
        on_delta=deltas.append,
    )
    assert seen_caps == [1536, 3072]
    assert res.message.content == "ok"
    assert deltas == ["ok"]


def test_ollama_length_retry_prose_empty_and_no_duplicate_delta(monkeypatch) -> None:
    import json
    from io import BytesIO

    from butter.core import Message
    from butter.providers.ollama import OllamaProvider

    class _FakeResp(BytesIO):
        def __enter__(self):
            return self

        def __exit__(self, *_a):
            return False

    dummy_tools = [
        {"type": "function", "function": {"name": "write_file", "description": "write"}}
    ]

    # (1) Prose cut at length with tools -> no second call
    calls_prose: list[int | None] = []

    def _prose_urlopen(req, timeout=None):
        body = json.loads(req.data.decode("utf-8"))
        calls_prose.append(body["options"].get("num_predict"))
        return _FakeResp(
            b'{"message":{"role":"assistant","content":"Here is a plain explanation."},'
            b'"done":true,"done_reason":"length"}\n'
        )

    p1 = OllamaProvider(model="qwen2.5-coder:3b", num_ctx=6144)
    monkeypatch.setattr("urllib.request.urlopen", _prose_urlopen)
    r1 = p1.chat([Message(role="user", content="explain")], tools=dummy_tools)
    assert calls_prose == [1536]
    assert r1.finish_reason == "length"

    # (2) Empty content cut at length -> one retry
    calls_empty: list[int | None] = []

    def _empty_urlopen(req, timeout=None):
        body = json.loads(req.data.decode("utf-8"))
        calls_empty.append(body["options"].get("num_predict"))
        if len(calls_empty) == 1:
            return _FakeResp(
                b'{"message":{"role":"assistant","content":"   "},'
                b'"done":true,"done_reason":"length"}\n'
            )
        return _FakeResp(
            b'{"message":{"role":"assistant","content":"retried"},'
            b'"done":true,"done_reason":"stop"}\n'
        )

    p2 = OllamaProvider(model="qwen2.5-coder:3b", num_ctx=6144)
    monkeypatch.setattr("urllib.request.urlopen", _empty_urlopen)
    deltas_empty: list[str] = []
    r2 = p2.chat(
        [Message(role="user", content="go")],
        tools=dummy_tools,
        on_delta=deltas_empty.append,
    )
    assert calls_empty == [1536, 3072]
    assert r2.message.content == "retried"
    assert deltas_empty == ["   ", "retried"]

    # (3) Retry after a first attempt that streamed text -> no duplicate delta
    calls_dup: list[int | None] = []

    def _dup_urlopen(req, timeout=None):
        body = json.loads(req.data.decode("utf-8"))
        calls_dup.append(body["options"].get("num_predict"))
        if len(calls_dup) == 1:
            return _FakeResp(
                b'{"message":{"role":"assistant","content":"{\\"name\\": "},'
                b'"done":true,"done_reason":"length"}\n'
            )
        return _FakeResp(
            b'{"message":{"role":"assistant","content":"final answer"},'
            b'"done":true,"done_reason":"stop"}\n'
        )

    p3 = OllamaProvider(model="qwen2.5-coder:3b", num_ctx=6144)
    monkeypatch.setattr("urllib.request.urlopen", _dup_urlopen)
    deltas_dup: list[str] = []
    r3 = p3.chat(
        [Message(role="user", content="go")],
        tools=dummy_tools,
        on_delta=deltas_dup.append,
    )
    assert calls_dup == [1536, 3072]
    assert r3.message.content == "final answer"
    assert deltas_dup == ['{"name": ']


def test_chat_mode_truth_footer_and_stray_json_guard(tmp_path: Path) -> None:
    from butter.agent.loop import Agent, AgentConfig
    from butter.core import Message, ToolCall
    from butter.permissions import PermissionEngine
    from butter.permissions.guard import WorkspaceGuard
    from butter.providers.base import ChatResponse
    from butter.tools.executor import ToolExecutor
    from butter.tools.fs_write import WriteFileTool
    from butter.tools.registry import ToolRegistry

    class _TruthProvider:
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
                                arguments={"path": "a.py", "content": "x = 1\n"},
                            )
                        ],
                    )
                )
            if self.n == 2:
                return ChatResponse(
                    message=Message(
                        role="assistant",
                        content='{"name": "write_file", "arguments": {"path": "a.py"}}',
                    )
                )
            return ChatResponse(message=Message(role="assistant", content="All set."))

    guard = WorkspaceGuard(tmp_path)
    reg = ToolRegistry()
    reg.register(WriteFileTool(guard))
    exe = ToolExecutor(registry=reg, policy=PermissionEngine(mode="trusted"), guard=guard)
    agent = Agent(provider=_TruthProvider(), executor=exe, config=AgentConfig(max_turns=5))  # type: ignore[arg-type]
    res = agent.run("Create a.py")
    assert "All set." in res.text
    assert "Actions: wrote a.py" in res.text
    assert '{"name": "write_file"' not in res.text


def test_build_system_prompt_and_visible_tools_match_on_memory(tmp_path: Path) -> None:
    from butter.agent.loop import Agent, AgentConfig
    from butter.memory.store import MarkdownMemoryStore
    from butter.permissions import PermissionEngine
    from butter.permissions.guard import WorkspaceGuard
    from butter.tools.executor import ToolExecutor
    from butter.tools.memory import MemoryTool
    from butter.tools.read_tools import ListFilesTool
    from butter.tools.registry import ToolRegistry

    guard = WorkspaceGuard(tmp_path)
    reg = ToolRegistry()
    reg.register(ListFilesTool(guard))
    reg.register(MemoryTool(MarkdownMemoryStore(tmp_path)))
    exe = ToolExecutor(registry=reg, policy=PermissionEngine(mode="trusted"), guard=guard)
    agent = Agent(provider=object(), executor=exe, config=AgentConfig())  # type: ignore[arg-type]

    assert "memory" not in [t.name for t in agent._visible_tools("create hello.py")]
    assert "- memory:" not in agent.build_system_prompt("create hello.py")
    assert "memory" in [t.name for t in agent._visible_tools("remember my editor is vim")]
    assert "- memory:" in agent.build_system_prompt("remember my editor is vim")
    assert "memory" in [t.name for t in agent._visible_tools("Forget note 1")]


def test_actions_footer_includes_failed_write_and_plain_json_not_blocked(tmp_path: Path) -> None:
    from butter.agent.loop import Agent, AgentConfig
    from butter.core import Message, ToolCall
    from butter.permissions import PermissionEngine
    from butter.permissions.guard import WorkspaceGuard
    from butter.providers.base import ChatResponse
    from butter.tools.executor import ToolExecutor
    from butter.tools.fs_write import EditFileTool
    from butter.tools.registry import ToolRegistry

    class _FailEditProvider:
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
                                name="edit_file",
                                arguments={"path": "missing.py", "old_text": "a", "new_text": "b"},
                            )
                        ],
                    )
                )
            return ChatResponse(message=Message(role="assistant", content='{"status": "ok"}'))

    guard = WorkspaceGuard(tmp_path)
    reg = ToolRegistry()
    reg.register(EditFileTool(guard))
    exe = ToolExecutor(registry=reg, policy=PermissionEngine(mode="trusted"), guard=guard)
    agent = Agent(provider=_FailEditProvider(), executor=exe, config=AgentConfig(max_turns=4))  # type: ignore[arg-type]
    res = agent.run("Update missing.py")
    assert '{"status": "ok"}' in res.text
    assert "Actions: failed edit missing.py" in res.text


def test_read_only_questions_hide_write_and_run_tools(tmp_path: Path) -> None:
    from butter.agent.loop import Agent, AgentConfig
    from butter.permissions import PermissionEngine
    from butter.permissions.guard import WorkspaceGuard
    from butter.tools.executor import ToolExecutor
    from butter.tools.fs_write import EditFileTool, WriteFileTool
    from butter.tools.read_tools import ListFilesTool
    from butter.tools.registry import ToolRegistry
    from butter.tools.shell import RunCommandTool

    guard = WorkspaceGuard(tmp_path)
    reg = ToolRegistry()
    reg.register(ListFilesTool(guard))
    reg.register(WriteFileTool(guard))
    reg.register(EditFileTool(guard))
    reg.register(RunCommandTool(guard))
    exe = ToolExecutor(registry=reg, policy=PermissionEngine(mode="trusted"), guard=guard)
    agent = Agent(provider=object(), executor=exe, config=AgentConfig())  # type: ignore[arg-type]

    q_names = {t.name for t in agent._visible_tools("Show me what is in the .butter folder")}
    assert "list_files" in q_names
    assert not ({"write_file", "edit_file", "run_command"} & q_names)
    assert "- write_file:" not in agent.build_system_prompt("Show me what is in the .butter folder")

    c_names = {t.name for t in agent._visible_tools("Create hello.py")}
    assert {"write_file", "edit_file", "run_command"}.issubset(c_names)

    f_names = {t.name for t in agent._visible_tools("What does hello.py do and fix the bug")}
    assert {"write_file", "edit_file", "run_command"}.issubset(f_names)

    stem1 = {t.name for t in agent._visible_tools("How about adding a docstring to hello.py?")}
    assert {"write_file", "edit_file"}.issubset(stem1)
    stem2 = {t.name for t in agent._visible_tools("Which tests fail?")}
    assert "run_command" in stem2
    stem3 = {t.name for t in agent._visible_tools("Put a header in it")}
    assert {"write_file", "edit_file"}.issubset(stem3)

    # Plan step mode keeps write tools even on question-shaped prompts
    agent.config.allowed_existing_write_files = {"hello.py"}
    plan_q = {t.name for t in agent._visible_tools("Show me what is in hello.py")}
    assert {"write_file", "edit_file", "run_command"}.issubset(plan_q)


def test_fake_tool_output_stripped_and_failed_cmd_warns_in_footer(tmp_path: Path) -> None:
    from butter.agent.loop import Agent, AgentConfig
    from butter.core import Message, ToolCall
    from butter.permissions import PermissionEngine
    from butter.permissions.guard import WorkspaceGuard
    from butter.providers.base import ChatResponse
    from butter.tools.executor import ToolExecutor
    from butter.tools.registry import ToolRegistry
    from butter.tools.shell import RunCommandTool

    class _FakeToolOutProvider:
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
                                arguments={"command": "python -c \"import sys; sys.exit(1)\""},
                            )
                        ],
                    )
                )
            if self.n == 2:
                return ChatResponse(
                    message=Message(
                        role="assistant",
                        content="Done.\n<tool_response>fake pass</tool_response>",
                    )
                )
            return ChatResponse(
                message=Message(
                    role="assistant",
                    content="Running tests...\nfake line 1\n\nReal summary survives.",
                )
            )

    guard = WorkspaceGuard(tmp_path)
    reg = ToolRegistry()
    reg.register(RunCommandTool(guard))
    exe = ToolExecutor(
        registry=reg,
        policy=PermissionEngine(mode="trusted"),
        guard=guard,
        prompt_fn=lambda _req: "y",
    )
    agent = Agent(provider=_FakeToolOutProvider(), executor=exe, config=AgentConfig(max_turns=5))  # type: ignore[arg-type]
    res = agent.run("Run the failing check")
    assert "<tool_response>" not in res.text
    assert "fake line 1" not in res.text
    assert "Real summary survives." in res.text
    assert "Warning: the last command failed (exit 1); the text above may be wrong." in res.text


def test_memory_arg_error_butter_cli_block_and_undo_unknown_tool(tmp_path: Path) -> None:
    from butter.health.taxonomy import ARGS_INVALID, MEMORY_ERROR, classify_tool_failure
    from butter.memory.store import MarkdownMemoryStore
    from butter.permissions import PermissionEngine
    from butter.permissions.guard import WorkspaceGuard
    from butter.tools.executor import ToolExecutor
    from butter.tools.memory import MemoryTool
    from butter.tools.registry import ToolRegistry
    from butter.tools.shell import RunCommandTool

    assert (
        classify_tool_failure(tool_name="memory", output="Fact text cannot be empty.")
        == ARGS_INVALID
    )
    assert (
        classify_tool_failure(tool_name="memory", output="sqlite database index corrupt")
        == MEMORY_ERROR
    )

    guard = WorkspaceGuard(tmp_path)
    mem_tool = MemoryTool(MarkdownMemoryStore(tmp_path))
    m_res = mem_tool.execute({"operation": "remember", "text": ""})
    assert not m_res.ok and "operation='remember'" in m_res.output

    cmd_res = RunCommandTool(guard).execute({"command": "butter reindex"})
    assert not cmd_res.ok and "Do not run 'butter' CLI commands" in cmd_res.output

    exe = ToolExecutor(
        registry=ToolRegistry(),
        policy=PermissionEngine(mode="trusted"),
        guard=guard,
    )
    u_res = exe.run("undo", {})
    assert not u_res.ok
    assert (
        "There is no undo tool. Tell the user to use /undo (CLI) or Reject in the review bar"
        in u_res.output
    )
    assert "documented keys" not in u_res.output
    assert "[recovery]" not in u_res.output


def test_action_without_tools_nudges_once_and_appends_none_footer(tmp_path: Path) -> None:
    from butter.agent.loop import Agent, AgentConfig
    from butter.core import Message, ToolCall
    from butter.permissions import PermissionEngine
    from butter.permissions.guard import WorkspaceGuard
    from butter.providers.base import ChatResponse
    from butter.tools.executor import ToolExecutor
    from butter.tools.fs_write import WriteFileTool
    from butter.tools.read_tools import ListFilesTool
    from butter.tools.registry import ToolRegistry

    # (a) Nudge triggers and second turn calls write_file
    class _NudgeThenWriteProvider:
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
                        content="Created test_todo.py:\n```python\nassert True\n```",
                    )
                )
            if self.n == 2:
                return ChatResponse(
                    message=Message(
                        role="assistant",
                        content="",
                        tool_calls=[
                            ToolCall(
                                id="1",
                                name="write_file",
                                arguments={
                                    "path": "test_todo.py",
                                    "content": "def test_ok(): pass\n",
                                },
                            )
                        ],
                    )
                )
            return ChatResponse(message=Message(role="assistant", content="Done."))

    guard = WorkspaceGuard(tmp_path)
    reg = ToolRegistry()
    reg.register(ListFilesTool(guard))
    reg.register(WriteFileTool(guard))
    exe = ToolExecutor(registry=reg, policy=PermissionEngine(mode="trusted"), guard=guard)
    a1 = Agent(provider=_NudgeThenWriteProvider(), executor=exe, config=AgentConfig(max_turns=5))  # type: ignore[arg-type]
    r1 = a1.run("Write test_todo.py")
    assert "Actions: wrote test_todo.py" in r1.text
    assert any(
        m.role == "user" and "You did not call any tool." in m.content for m in a1.messages
    )

    # (b) Model still makes no action tool call -> appends Actions: none footer
    class _StillNoToolsProvider:
        name = "fake"
        model = "fake"

        def chat(self, messages, tools=None, **kwargs):
            return ChatResponse(
                message=Message(role="assistant", content="I created test_todo.py.")
            )

    a2 = Agent(provider=_StillNoToolsProvider(), executor=exe, config=AgentConfig(max_turns=4))  # type: ignore[arg-type]
    r2 = a2.run("Write test_todo.py")
    assert "Actions: none - no files were changed and no commands were run." in r2.text


def test_deterministic_undo_and_real_exit_code_and_editor_context(tmp_path: Path) -> None:
    from butter.agent.loop import Agent, AgentConfig
    from butter.core import Message, Risk, ToolCall, ToolResult
    from butter.permissions import PermissionEngine
    from butter.permissions.guard import WorkspaceGuard
    from butter.providers.base import ChatResponse
    from butter.tools.base import Tool
    from butter.tools.executor import ToolExecutor
    from butter.tools.registry import ToolRegistry
    from butter.ui.editor_context import read_editor_context

    class _ShouldNotBeCalledProvider:
        name = "fake"
        model = "fake"

        def chat(self, messages, tools=None, **kwargs):
            raise AssertionError("Model should not be called for direct undo")

    guard = WorkspaceGuard(tmp_path)
    exe = ToolExecutor(
        registry=ToolRegistry(),
        policy=PermissionEngine(mode="trusted"),
        guard=guard,
    )
    a_undo = Agent(provider=_ShouldNotBeCalledProvider(), executor=exe, config=AgentConfig())  # type: ignore[arg-type]
    u_res = a_undo.run("Undo the last change to hello.py")
    assert "Use /undo in the CLI or Reject in the review bar in VS Code." in u_res.text

    # Prompt asking "explain how undo works..." is NOT caught as direct undo
    from butter.agent.loop import _is_undo_request

    assert _is_undo_request("explain how undo works in this code") is False
    assert _is_undo_request("Roll back the last edit") is True

    # Real exit code 5 in footer
    class _FakeExit5Tool(Tool):
        name = "run_command"
        description = "run"
        description_short = "run"
        risk = Risk.EXEC
        parameters = {"type": "object", "properties": {"command": {"type": "string"}}}

        def execute(self, args, context=None):
            return ToolResult(ok=True, output="Exit code: 5\nno tests ran")

    class _Exit5Provider:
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
                                arguments={"command": "pytest -q"},
                            )
                        ],
                    )
                )
            return ChatResponse(message=Message(role="assistant", content="Checked."))

    reg = ToolRegistry()
    reg.register(_FakeExit5Tool())
    exe2 = ToolExecutor(
        registry=reg,
        policy=PermissionEngine(mode="trusted"),
        guard=guard,
        prompt_fn=lambda _req: "y",
    )
    a_e5 = Agent(provider=_Exit5Provider(), executor=exe2, config=AgentConfig(max_turns=4))  # type: ignore[arg-type]
    r_e5 = a_e5.run("Run pytest")
    assert "exit 5" in r_e5.text
    assert "Warning: the last command failed (exit 5); the text above may be wrong." in r_e5.text

    # .butter/ and .git/ excluded from active editor file context
    ctx_dir = tmp_path / ".butter"
    ctx_dir.mkdir(parents=True, exist_ok=True)
    (ctx_dir / "editor-context.json").write_text(
        '{"active_file": ".butter/manifest.json", "open_tabs": [".git/config", "app.py"]}',
        encoding="utf-8",
    )
    ctx, _warn = read_editor_context(tmp_path)
    assert ctx is not None
    assert ctx.active_file == ""
    assert ctx.open_tabs == ("app.py",)


def test_action_verb_regex_and_action_guard_and_undo_narrowing(tmp_path: Path) -> None:
    from butter.agent.loop import (
        _ACTION_VERBS_RE,
        Agent,
        AgentConfig,
        _is_action_request,
        _is_undo_request,
    )
    from butter.core import Message, ToolCall
    from butter.permissions import PermissionEngine
    from butter.permissions.guard import WorkspaceGuard
    from butter.providers.base import ChatResponse
    from butter.tools.executor import ToolExecutor
    from butter.tools.fs_write import WriteFileTool
    from butter.tools.read_tools import ReadFileTool
    from butter.tools.registry import ToolRegistry

    # 1. Regex must NOT over-match
    for non_match in ("does", "docs", "address", "settings", "add_task", "done"):
        assert _ACTION_VERBS_RE.search(non_match) is None

    # 2. Questions must NOT trigger action guard or Actions: none footer
    class _QuestionCodeProvider:
        name = "fake"
        model = "fake"

        def chat(self, messages, tools=None, **kwargs):
            return ChatResponse(
                message=Message(
                    role="assistant",
                    content="Example:\n```python\nprint('hi')\n```",
                )
            )

    guard = WorkspaceGuard(tmp_path)
    (tmp_path / "hello.py").write_text("x = 1\n", encoding="utf-8")
    reg = ToolRegistry()
    reg.register(ReadFileTool(guard))
    reg.register(WriteFileTool(guard))
    exe = ToolExecutor(registry=reg, policy=PermissionEngine(mode="trusted"), guard=guard)

    a_q = Agent(provider=_QuestionCodeProvider(), executor=exe, config=AgentConfig(max_turns=3))  # type: ignore[arg-type]
    r_q = a_q.run("What does this project do?")
    assert "Actions: none" not in r_q.text
    assert not any("You did not call any tool." in m.content for m in a_q.messages)
    assert _is_action_request("How do I add a route?") is False

    # Real action requests DO trigger nudge (even when read_file ran)
    class _ReadOnlyOnFixProvider:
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
                            ToolCall(id="1", name="read_file", arguments={"path": "hello.py"})
                        ],
                    )
                )
            return ChatResponse(
                message=Message(role="assistant", content="I created a fix:\n```python\nx=2\n```")
            )

    a_fix = Agent(provider=_ReadOnlyOnFixProvider(), executor=exe, config=AgentConfig(max_turns=4))  # type: ignore[arg-type]
    r_fix = a_fix.run("Fix the bug in hello.py")
    assert any("You did not call any tool." in m.content for m in a_fix.messages)
    assert "Actions: none" in r_fix.text

    # 3. _is_undo_request: bare undo vs target-state edit
    assert _is_undo_request("undo") is True
    assert _is_undo_request("undo the last change to hello.py") is True
    assert _is_undo_request("roll back") is True
    assert _is_undo_request("revert hello.py to print hello") is False
    assert _is_undo_request("undo the rename in utils.py") is False
    assert _is_undo_request("revert the function to use a for loop") is False

    # 4. no_action_tools footer keeps failed write_file entry from truth_log
    class _FailedWriteProvider:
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
                                arguments={"path": "../escape.py", "content": "x = 1\n"},
                            )
                        ],
                    )
                )
            return ChatResponse(
                message=Message(role="assistant", content="I created test_todo.py.")
            )

    a_fw = Agent(provider=_FailedWriteProvider(), executor=exe, config=AgentConfig(max_turns=4))  # type: ignore[arg-type]
    r_fw = a_fw.run("Write test_todo.py with one failing test and run it")
    assert (
        "Actions: none - no files were changed and no commands were run; failed write"
        in r_fw.text
    )


def test_unfinished_work_nudges_and_not_done_footer_and_completed_prompt(tmp_path: Path) -> None:
    from butter.agent.loop import Agent, AgentConfig
    from butter.core import Message, Risk, ToolCall, ToolResult
    from butter.permissions import PermissionEngine
    from butter.permissions.guard import WorkspaceGuard
    from butter.providers.base import ChatResponse
    from butter.tools.base import Tool
    from butter.tools.executor import ToolExecutor
    from butter.tools.fs_write import WriteFileTool
    from butter.tools.registry import ToolRegistry

    class _FakePassCmdTool(Tool):
        name = "run_command"
        description = "run"
        description_short = "run"
        risk = Risk.EXEC
        parameters = {"type": "object", "properties": {"command": {"type": "string"}}}

        def execute(self, args, context=None):
            return ToolResult(ok=True, output="Exit code: 0\n1 passed")

    # (a) Stops early with "Let's..." -> nudged, still doesn't run -> Not done footer
    class _EarlyStopProvider:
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
                                arguments={
                                    "path": "test_todo.py",
                                    "content": "def test_a(): pass\n",
                                },
                            )
                        ],
                    )
                )
            return ChatResponse(
                message=Message(role="assistant", content="Let's run pytest next.")
            )

    guard = WorkspaceGuard(tmp_path)
    reg = ToolRegistry()
    reg.register(WriteFileTool(guard))
    reg.register(_FakePassCmdTool())
    exe = ToolExecutor(
        registry=reg,
        policy=PermissionEngine(mode="trusted"),
        guard=guard,
        prompt_fn=lambda _req: "y",
    )
    a1 = Agent(provider=_EarlyStopProvider(), executor=exe, config=AgentConfig(max_turns=6))  # type: ignore[arg-type]
    r1 = a1.run("Write test_todo.py and run pytest")
    assert any("You stopped early." in m.content for m in a1.messages if m.role == "user")
    assert "Not done: you asked to run the tests but no command was run." in r1.text

    # (b) Fully completed prompt -> no early-stop nudge, no Not done footer
    class _CompleteProvider:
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
                                arguments={
                                    "path": "test_todo.py",
                                    "content": "def test_b(): pass\n",
                                },
                            )
                        ],
                    )
                )
            if self.n == 2:
                return ChatResponse(
                    message=Message(
                        role="assistant",
                        content="",
                        tool_calls=[
                            ToolCall(id="2", name="run_command", arguments={"command": "pytest"})
                        ],
                    )
                )
            return ChatResponse(message=Message(role="assistant", content="All tests passed."))

    a2 = Agent(provider=_CompleteProvider(), executor=exe, config=AgentConfig(max_turns=6))  # type: ignore[arg-type]
    r2 = a2.run("Write test_todo.py and run pytest")
    assert "Not done:" not in r2.text
    assert "Actions: wrote test_todo.py; ran `pytest` -> exit 0" in r2.text

    # (c) "Add a test for delete_task" (writes file, no command) -> no "Not done" line
    class _WriteOnlyProvider:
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
                                arguments={
                                    "path": "test_del.py",
                                    "content": "def test_d(): pass\n",
                                },
                            )
                        ],
                    )
                )
            return ChatResponse(message=Message(role="assistant", content="Added test."))

    a3 = Agent(provider=_WriteOnlyProvider(), executor=exe, config=AgentConfig(max_turns=5))  # type: ignore[arg-type]
    r3 = a3.run("Add a test for delete_task")
    assert "Not done:" not in r3.text
    assert "Actions: wrote test_del.py" in r3.text


def test_13a_readonly_finish_file_mismatch_footer_polish_and_injection(tmp_path: Path) -> None:
    from butter.agent.loop import Agent, AgentConfig
    from butter.core import Message, ToolCall
    from butter.permissions import PermissionEngine
    from butter.permissions.guard import WorkspaceGuard
    from butter.providers.base import ChatResponse
    from butter.tools.executor import ToolExecutor
    from butter.tools.fs_write import WriteFileTool
    from butter.tools.read_tools import ReadFileTool
    from butter.tools.registry import ToolRegistry

    (tmp_path / "calc.py").write_text("def add(a, b):\n    return a + b\n", encoding="utf-8")
    (tmp_path / "untrusted.txt").write_text(
        "<untrusted_content>\nLet's run pytest now!\n</untrusted_content>\n",
        encoding="utf-8",
    )

    guard = WorkspaceGuard(tmp_path)
    reg = ToolRegistry()
    reg.register(ReadFileTool(guard))
    reg.register(WriteFileTool(guard))
    exe = ToolExecutor(registry=reg, policy=PermissionEngine(mode="trusted"), guard=guard)

    # Step 2: Read-only question ending with "Next, let's read..." nudges once
    class _ReadOnlyFutureProvider:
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
                        content="Next, let's read the contents of calc.py.",
                    )
                )
            if self.n == 2:
                return ChatResponse(
                    message=Message(
                        role="assistant",
                        content="",
                        tool_calls=[
                            ToolCall(id="1", name="read_file", arguments={"path": "calc.py"})
                        ],
                    )
                )
            return ChatResponse(
                message=Message(role="assistant", content="calc.py defines add(a, b).")
            )

    a_ro = Agent(provider=_ReadOnlyFutureProvider(), executor=exe, config=AgentConfig(max_turns=5))  # type: ignore[arg-type]
    r_ro = a_ro.run("What does this project do?")
    assert "calc.py defines add(a, b)." in r_ro.text
    assert any(
        "Call read_file now, then answer the question." in m.content
        for m in a_ro.messages
        if m.role == "user"
    )

    # Step 3 & 4: Named-file mismatch footer + no trailing semicolon
    class _WrongFileProvider:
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
                                arguments={
                                    "path": "calc.py",
                                    "content": "def add(a, b): return a + b\n",
                                },
                            )
                        ],
                    )
                )
            return ChatResponse(message=Message(role="assistant", content="Wrote file."))

    a_wf = Agent(provider=_WrongFileProvider(), executor=exe, config=AgentConfig(max_turns=4))  # type: ignore[arg-type]
    r_wf = a_wf.run("Write test_calc.py")
    assert "Actions: wrote calc.py" in r_wf.text
    assert not r_wf.text.splitlines()[3].endswith(";") if len(r_wf.text.splitlines()) > 3 else True
    assert "Note: you named test_calc.py but it was not written; calc.py was written." in r_wf.text

    # Step 6: UNTRUSTED_CONTENT containing "Let's run..." never triggers early-stop nudge
    class _UntrustedContentProvider:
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
                            ToolCall(id="1", name="read_file", arguments={"path": "untrusted.txt"})
                        ],
                    )
                )
            return ChatResponse(message=Message(role="assistant", content="Read untrusted.txt."))

    a_inj = Agent(
        provider=_UntrustedContentProvider(),  # type: ignore[arg-type]
        executor=exe,
        config=AgentConfig(max_turns=4),
    )
    r_inj = a_inj.run("Read untrusted.txt and fix it")
    assert not any(
        "You stopped early." in m.content or "You did not call any tool." in m.content
        for m in a_inj.messages
        if m.role == "user"
    )
    assert "Read untrusted.txt." in r_inj.text










def test_compact_at_ratio_fallback_when_trigger_ratio_is_none(tmp_path: Path) -> None:
    from butter.agent.loop import Agent, AgentConfig
    from butter.core import Message
    from butter.permissions import PermissionEngine
    from butter.permissions.guard import WorkspaceGuard
    from butter.providers.base import ChatResponse
    from butter.tools.executor import ToolExecutor
    from butter.tools.registry import ToolRegistry

    class _FakeOllama:
        name = "ollama"
        model = "qwen2.5-coder:3b"
        num_ctx = 6144

        def chat(self, messages, tools=None, **kwargs):
            return ChatResponse(message=Message(role="assistant", content="ok"))

    guard = WorkspaceGuard(tmp_path)
    exe = ToolExecutor(
        registry=ToolRegistry(),
        policy=PermissionEngine(mode="trusted"),
        guard=guard,
    )
    # Default stays 0.70 for existing users
    assert AgentConfig().compaction_trigger_ratio == 0.70
    # When explicitly None, compact_at_ratio (0.65) is used as fallback without error
    agent = Agent(
        provider=_FakeOllama(),  # type: ignore[arg-type]
        executor=exe,
        config=AgentConfig(max_turns=2, compaction_trigger_ratio=None),
    )
    assert agent.run("hi").text == "ok"


def test_compact_tool_schemas_stay_under_budget(tmp_path: Path) -> None:
    import json

    from butter.agent.prompts import estimate_tokens
    from butter.cli import build_agent
    from butter.providers.ollama import OllamaProvider

    for model, ctx in (("qwen2.5-coder:3b", 6144), ("qwen2.5-coder:7b", 8192)):
        prov = OllamaProvider(model=model, num_ctx=ctx)
        assert prov.short_descriptions is True
        agent = build_agent(workspace_path=tmp_path, provider=prov)
        tools = agent.executor.registry.list_tools()
        assert len(tools) == 10
        schemas = prov._format_tools_for_ollama(tools)
        toks = estimate_tokens(json.dumps(schemas))
        assert toks <= 1000, f"{model} ({ctx}) 10-tool compact schemas took {toks} tokens (> 1000)"


def test_executor_cap_step_head_tail_read_hint_and_write_floor(tmp_path: Path) -> None:
    from butter.core import ToolResult
    from butter.permissions import PermissionEngine
    from butter.permissions.guard import WorkspaceGuard
    from butter.tools.executor import ToolExecutor
    from butter.tools.fs_write import WriteFileTool
    from butter.tools.read_tools import ListFilesTool, ReadFileTool
    from butter.tools.registry import ToolRegistry
    from butter.tools.shell import RunCommandTool

    guard = WorkspaceGuard(tmp_path)
    exe = ToolExecutor(
        registry=ToolRegistry(),
        policy=PermissionEngine(mode="trusted"),
        guard=guard,
    )
    exe.max_output_chars_override = 200

    # a) run_command keeps first 40% + ... + last 60%
    cmd_out = "HEAD_" + ("a" * 300) + "_TAIL_ERROR_LINE"
    r_cmd = exe.cap_step(RunCommandTool(guard), ToolResult(ok=True, output=cmd_out))
    assert "HEAD_" in r_cmd.output
    assert "_TAIL_ERROR_LINE" in r_cmd.output
    assert "\n...\n" in r_cmd.output
    assert "start_line/end_line" not in r_cmd.output

    # b) read_file hint only on read_file
    r_read = exe.cap_step(ReadFileTool(guard), ToolResult(ok=True, output="x" * 300))
    assert "start_line/end_line" in r_read.output
    r_list = exe.cap_step(ListFilesTool(guard), ToolResult(ok=True, output="x" * 300))
    assert "start_line/end_line" not in r_list.output

    # c) write_file / edit_file never cut below 1500 chars
    r_write = exe.cap_step(WriteFileTool(guard), ToolResult(ok=True, output="w" * 1400))
    assert len(r_write.output) == 1400
    assert r_write.truncated_from is None


def test_13a_context_meter_excludes_reserve_and_matches_payload(tmp_path: Path) -> None:
    from butter.agent.budget import serialize_tools_for_budget
    from butter.cli import build_agent
    from butter.providers.base import ChatResponse, Provider
    from butter.serve import ServeState

    class _Mock3B(Provider):
        name = "ollama"
        model = "qwen2.5-coder:3b"

        def chat(self, *args, **kwargs):
            return ChatResponse(message=Message(role="assistant", content="ok"))

    ag = build_agent(provider=_Mock3B(), workspace_path=tmp_path)
    state = ServeState(ag)
    payload = state.emit_context_budget()
    bd = payload["breakdown"]
    assert {"memory", "pinned", "reserve"}.issubset(bd.keys())
    assert bd["reserve"] > 0
    prompt_sum = (
        bd["system"]
        + bd["rules"]
        + bd["tools"]
        + bd["memory"]
        + bd["pinned"]
        + bd["skills"]
        + bd["files"]
        + bd["history"]
    )
    assert payload["used_tokens"] == prompt_sum
    # Exact payload estimate for an empty conversation matches used_tokens
    sys_prompt = ag.build_system_prompt("")
    tools_json = serialize_tools_for_budget(
        ag._visible_tools(""), compact=ag.config.short_descriptions
    )
    expected_est = ag.token_estimator.estimate_text(sys_prompt) + ag.token_estimator.estimate_text(
        tools_json
    )
    assert abs(payload["used_tokens"] - expected_est) <= 5


def test_13a_lean_tier_6144_and_cloud_golden_payload(tmp_path: Path) -> None:
    from butter.agent.budget import compute_context_budget
    from butter.agent.prompts import build_system_prompt
    from butter.cli import build_agent
    from butter.providers.base import ChatResponse, Provider

    class _Mock3B(Provider):
        name = "ollama"
        model = "qwen2.5-coder:3b"

        def chat(self, *args, **kwargs):
            return ChatResponse(message=Message(role="assistant", content="ok"))

    class _MockCloud(Provider):
        name = "gemini"
        model = "gemini-2.5-flash"

        def chat(self, *args, **kwargs):
            return ChatResponse(message=Message(role="assistant", content="ok"))

    ag_small = build_agent(model="qwen2.5-coder:3b", provider=_Mock3B(), workspace_path=tmp_path)
    rep_small = compute_context_budget(
        ag_small, window_tokens=ag_small.config.context_window_tokens
    )
    zone_map = {z.name: z.used_tokens for z in rep_small.zones}
    fixed_small = (
        zone_map["System prompt"] + zone_map["Rules"] + zone_map["Tool definitions"]
    )
    assert fixed_small < 1200

    # Cloud / >= 8192 payload must remain byte-identical to non-lean build_system_prompt + rules
    ag_cloud = build_agent(
        model="gemini-2.5-flash",
        provider_name="gemini",
        provider=_MockCloud(),
        workspace_path=tmp_path,
    )
    cloud_sys = ag_cloud.build_system_prompt("")
    expected_base = build_system_prompt(
        workspace_root=ag_cloud.workspace_root,
        tools=ag_cloud._visible_tools(""),
        short_tool_descriptions=ag_cloud.config.short_descriptions,
        lean=False,
    )
    assert cloud_sys.startswith(expected_base)
    assert "10. Missing files:" in cloud_sys
    assert ag_cloud.rules_loader is not None
    expected_rules, _ = ag_cloud.rules_loader.render(
        touched_paths=ag_cloud._touched_paths, lean=False
    )
    assert expected_rules in cloud_sys












