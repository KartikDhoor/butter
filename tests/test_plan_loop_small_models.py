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

