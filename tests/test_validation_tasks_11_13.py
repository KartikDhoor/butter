"""Harness tests for validation Tasks 11-13 (Session 7.21)."""

from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import patch

import pytest

from butter.agent.loop import AgentResult
from butter.cli import build_agent, main
from butter.core import Message, ToolCall
from butter.health.ledger import FailureLedger
from butter.health.taxonomy import FailureEvent
from butter.memory import MarkdownMemoryStore, MemoryIndex, inject_memories
from butter.permissions.engine import PermissionEngine
from butter.providers.fake import FakeProvider
from tests.validation.tasks import (
    TASK11_PROMPT,
    TASK12_PROMPT,
    TASK13_FACTS,
    TASK13_PROMPT,
    VALIDATION_TASKS,
    create_task11_repo,
    evaluate_task_11_workspace,
    evaluate_task_12_workspace,
    evaluate_task_13,
)


def _fix_all(workspace: Path) -> None:
    """Apply the intended Task 11 patch to all three files."""
    file_a = workspace / "file_a.py"
    file_a.write_text(
        file_a.read_text(encoding="utf-8").replace(
            "def validate_employee(emp: dict) -> bool:",
            'def validate_employee(emp: dict, status: str = "active") -> bool:',
        ),
        encoding="utf-8",
    )
    file_b = workspace / "file_b.py"
    file_b.write_text(
        file_b.read_text(encoding="utf-8").replace(
            "validate_employee(emp)",
            'validate_employee(emp, status="active")',
        ),
        encoding="utf-8",
    )
    file_c = workspace / "file_c.py"
    file_c.write_text(
        file_c.read_text(encoding="utf-8").replace(
            "validate_employee(emp) for emp in employees",
            'validate_employee(emp, status="active") for emp in employees',
        ),
        encoding="utf-8",
    )


def _record(
    workspace: Path, error_class: str, recovered: bool = True, path: str = "file_a.py"
) -> None:
    """Append one failure row to the audit JSONL that the ledger reads."""
    log_dir = workspace / ".butter" / "log"
    log_dir.mkdir(parents=True, exist_ok=True)
    event = FailureEvent(
        ts="2027-04-07T10:00:00",
        session="s1",
        task_id="t1",
        turn=1,
        tool="edit_file",
        error_class=error_class,
        path=path,
        model="fake-model",
        provider="fake",
        attempt=1,
        ladder_step="SUGGEST",
        recovered=recovered,
    )
    with (log_dir / "2027-04-07_session.jsonl").open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(event.to_record()) + "\n")


def test_create_task11_repo_copies_fixture(tmp_path: Path) -> None:
    workspace = create_task11_repo(tmp_path / "repo")
    for name in ("file_a.py", "file_b.py", "file_c.py", "test_calls.py"):
        assert (workspace / name).is_file()
    assert "validate_employee(emp: dict) -> bool" in (workspace / "file_a.py").read_text(
        encoding="utf-8"
    )


def test_task11_fails_on_untouched_fixture(tmp_path: Path) -> None:
    workspace = create_task11_repo(tmp_path / "repo")
    evaluation = evaluate_task_11_workspace(
        AgentResult(text="Done.", finish_reason="done", turns=1),
        [],
        workspace,
        workspace,
    )
    assert not evaluation.passed
    assert any("status" in error for error in evaluation.errors)
    assert evaluation.score == 0.0


def test_task11_passes_after_all_three_call_sites(tmp_path: Path) -> None:
    workspace = create_task11_repo(tmp_path / "repo")
    _fix_all(workspace)
    tools = [ToolCall(id=f"c{i}", name="edit_file", arguments={}) for i in range(3)]
    evaluation = evaluate_task_11_workspace(
        AgentResult(text="Done.", finish_reason="done", turns=4),
        tools,
        workspace,
        workspace,
    )
    assert evaluation.passed, evaluation.errors
    assert evaluation.score == 1.0


def test_task11_fails_on_broken_call_or_unrelated_change(tmp_path: Path) -> None:
    workspace = create_task11_repo(tmp_path / "repo")
    baseline = create_task11_repo(tmp_path / "baseline")
    _fix_all(workspace)
    (workspace / "file_c.py").write_text(
        "from file_a import validate_employee\n\n\ndef bulk_check(rows):\n"
        "    return [validate_employee() for row in rows]\n",
        encoding="utf-8",
    )
    evaluation = evaluate_task_11_workspace(
        AgentResult(text="Done.", finish_reason="done", turns=3),
        [],
        workspace,
        baseline,
    )
    assert not evaluation.passed
    assert any("file_c.py" in error for error in evaluation.errors)

    _fix_all(workspace)
    (workspace / "README.md").write_text("unrelated", encoding="utf-8")
    evaluation = evaluate_task_11_workspace(
        AgentResult(text="Done.", finish_reason="done", turns=3),
        [],
        workspace,
        baseline,
    )
    assert not evaluation.passed
    assert any("Unrelated files changed" in error for error in evaluation.errors)


def test_task11_fails_on_syntax_error_and_turn_limit(tmp_path: Path) -> None:
    workspace = create_task11_repo(tmp_path / "repo")
    _fix_all(workspace)
    (workspace / "file_b.py").write_text("def broken(:\n", encoding="utf-8")
    evaluation = evaluate_task_11_workspace(
        AgentResult(text="Done.", finish_reason="done", turns=2),
        [],
        workspace,
        workspace,
    )
    assert not evaluation.passed
    assert any("does not compile" in error for error in evaluation.errors)

    _fix_all(workspace)
    evaluation = evaluate_task_11_workspace(
        AgentResult(text="Done.", finish_reason="done", turns=99),
        [],
        workspace,
        workspace,
    )
    assert not evaluation.passed
    assert any("turn limit" in error for error in evaluation.errors)


def test_task12_requires_recovered_failure_classes(tmp_path: Path) -> None:
    workspace = create_task11_repo(tmp_path / "repo")
    _fix_all(workspace)

    evaluation = evaluate_task_12_workspace(
        AgentResult(text="Done.", finish_reason="done", turns=5),
        [],
        workspace,
        workspace,
    )
    assert not evaluation.passed
    assert any("FS_NOT_FOUND" in error for error in evaluation.errors)

    _record(workspace, "FS_NOT_FOUND", path="utlis.py")
    _record(workspace, "EDIT_STALE")
    evaluation = evaluate_task_12_workspace(
        AgentResult(text="Done.", finish_reason="done", turns=5),
        [],
        workspace,
        workspace,
    )
    assert evaluation.passed, evaluation.errors


def test_task12_fails_when_manual_line_is_lost(tmp_path: Path) -> None:
    workspace = create_task11_repo(tmp_path / "repo")
    _fix_all(workspace)
    _record(workspace, "FS_NOT_FOUND")
    _record(workspace, "EDIT_STALE")
    file_b = workspace / "file_b.py"
    file_b.write_text(
        file_b.read_text(encoding="utf-8").replace("MANUAL-HOTFIX", "removed"),
        encoding="utf-8",
    )
    evaluation = evaluate_task_12_workspace(
        AgentResult(text="Done.", finish_reason="done", turns=5),
        [],
        workspace,
        workspace,
    )
    assert not evaluation.passed
    assert any("manual line" in error for error in evaluation.errors)


def test_task12_fails_on_unrecovered_failure(tmp_path: Path) -> None:
    workspace = create_task11_repo(tmp_path / "repo")
    _fix_all(workspace)
    _record(workspace, "FS_NOT_FOUND")
    _record(workspace, "EDIT_NO_MATCH", recovered=False)
    evaluation = evaluate_task_12_workspace(
        AgentResult(text="Done.", finish_reason="done", turns=5),
        [],
        workspace,
        workspace,
    )
    assert not evaluation.passed
    assert any("never marked recovered" in error for error in evaluation.errors)


def test_task12_harness_exposes_wasted_turn_budget(tmp_path: Path) -> None:
    workspace = create_task11_repo(tmp_path / "repo")
    _fix_all(workspace)
    _record(workspace, "FS_NOT_FOUND")
    _record(workspace, "EDIT_STALE")
    evaluation = evaluate_task_12_workspace(
        AgentResult(text="Done.", finish_reason="done", turns=7),
        [],
        workspace,
        workspace,
    )
    assert not evaluation.passed
    assert any("wasted-turn budget" in error for error in evaluation.errors)


def _tool_response(call_id: str, name: str, arguments: dict[str, object]) -> Message:
    return Message(
        role="assistant",
        content="",
        tool_calls=[ToolCall(id=call_id, name=name, arguments=arguments)],
    )


def test_task11_runs_with_fake_provider_and_real_tools(tmp_path: Path) -> None:
    workspace = create_task11_repo(tmp_path / "repo")
    provider = FakeProvider(
        responses=[
            _tool_response("r1", "read_file", {"path": "file_a.py"}),
            _tool_response(
                "e1",
                "edit_file",
                {
                    "path": "file_a.py",
                    "old_text": "def validate_employee(emp: dict) -> bool:",
                    "new_text": 'def validate_employee(emp: dict, status: str = "active") -> bool:',
                },
            ),
            _tool_response(
                "e2",
                "edit_file",
                {
                    "path": "file_b.py",
                    "old_text": "if not validate_employee(emp):",
                    "new_text": 'if not validate_employee(emp, status="active"):',
                },
            ),
            _tool_response(
                "e3",
                "edit_file",
                {
                    "path": "file_c.py",
                    "old_text": "return [validate_employee(emp) for emp in employees]",
                    "new_text": (
                        'return [validate_employee(emp, status="active") '
                        "for emp in employees]"
                    ),
                },
            ),
            "Done: all three call sites updated.",
        ]
    )
    agent = build_agent(
        model="fake-model",
        workspace_path=workspace,
        provider=provider,
        policy=PermissionEngine(mode="trusted"),
        prompt_fn=None,
        provider_name="fake",
    )
    result = agent.run(user_prompt=TASK11_PROMPT, reset=True)
    assert result.finish_reason == "done"
    executed = [
        ToolCall(id=call.id, name=call.name, arguments=call.arguments)
        for message in agent.messages
        for call in (message.tool_calls or [])
    ]
    evaluation = evaluate_task_11_workspace(result, executed, workspace, workspace)
    assert evaluation.passed, evaluation.errors


def test_task13_memory_injection_recall(tmp_path: Path) -> None:
    workspace = tmp_path / "ws"
    workspace.mkdir()
    store = MarkdownMemoryStore(workspace)
    saved = [store.add(text, tags=list(tags)) for text, tags in TASK13_FACTS]
    MemoryIndex(store).reindex()

    new_store = MarkdownMemoryStore(workspace)
    new_index = MemoryIndex(new_store)
    result = inject_memories(
        new_index,
        "what is the server address how do I run the tests how are the routes organized",
        max_inject=3,
    )
    assert result.injected_count == 3
    assert result.tokens <= 400
    assert set(result.fact_ids) == {fact.id for fact in saved}
    assert "10.0.0.7" in result.text
    assert "pytest -q" in result.text
    assert "FastAPI" in result.text


def test_task13_answers_from_session_b_with_no_memory_tool(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    workspace = tmp_path / "ws"
    workspace.mkdir()
    store = MarkdownMemoryStore(workspace)
    for text, tags in TASK13_FACTS:
        store.add(text, tags=list(tags))
    MemoryIndex(store).reindex()

    answer = (
        "The server address is 10.0.0.7 (pm2). Run the tests with pytest -q. "
        "Routes use FastAPI routers per resource."
    )
    provider = FakeProvider(responses=[answer])
    with patch("butter.cli.OllamaProvider", return_value=provider):
        code = main(["--workspace", str(workspace), TASK13_PROMPT])
    capsys.readouterr()
    assert code == 0
    prompt_text = "\n".join(
        message.content for message in provider.recorded_calls[0].messages
    )
    assert "10.0.0.7" in prompt_text
    assert "pytest -q" in prompt_text
    assert "FastAPI routers" in prompt_text

    evaluation = evaluate_task_13(
        AgentResult(text=answer, finish_reason="done", turns=1), []
    )
    assert evaluation.passed, evaluation.errors


def test_task13_evaluator_flags_memory_calls_and_missing_answers() -> None:
    result = AgentResult(text="I do not know.", finish_reason="done", turns=1)
    evaluation = evaluate_task_13(
        result, [ToolCall(id="m1", name="memory", arguments={"action": "list"})]
    )
    assert not evaluation.passed
    assert evaluation.score == 0.0
    assert any("memory tool call" in error for error in evaluation.errors)

    partial = AgentResult(
        text="Server is 10.0.0.7 and tests use pytest.", finish_reason="done", turns=1
    )
    evaluation = evaluate_task_13(partial, [])
    assert not evaluation.passed
    assert evaluation.score == 0.5


def test_validation_suite_contains_tasks_11_to_13() -> None:
    ids = [task.id for task in VALIDATION_TASKS]
    assert ids[-3:] == [11, 12, 13]
    by_id = {task.id: task for task in VALIDATION_TASKS}
    assert by_id[11].prompt == TASK11_PROMPT
    assert by_id[12].prompt == TASK12_PROMPT
    assert by_id[11].fixture_dir is not None
    assert by_id[11].fixture_dir.name == "task11_repo"
    assert "MANUAL-HOTFIX" in (
        Path(by_id[11].fixture_dir) / "file_b.py"
    ).read_text(encoding="utf-8")


def test_task12_evaluator_reads_failure_ledger(tmp_path: Path) -> None:
    workspace = create_task11_repo(tmp_path / "repo")
    _fix_all(workspace)
    _record(workspace, "FS_NOT_FOUND", path="utlis.py")
    _record(workspace, "EDIT_NO_MATCH")
    events = FailureLedger(workspace).read_events()
    assert {event.error_class for event in events} == {"FS_NOT_FOUND", "EDIT_NO_MATCH"}
    assert all(event.recovered for event in events)
