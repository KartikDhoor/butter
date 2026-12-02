"""Unit tests for the automated validation suite (tasks 1-4) and runner."""

from __future__ import annotations

from pathlib import Path

from butter.agent.loop import Agent, AgentResult
from butter.core import Message, ToolCall
from butter.permissions.guard import WorkspaceGuard
from butter.permissions.policy import PermissionPolicy
from butter.providers.fake import FakeProvider
from butter.tools.executor import ToolExecutor
from butter.tools.read_tools import create_default_registry
from tests.validation.runner import ValidationRunner
from tests.validation.tasks import (
    ValidationTask,
    evaluate_task_1,
    evaluate_task_2,
    evaluate_task_3,
    evaluate_task_4,
)


def test_evaluate_task_1():
    # Pass case
    good_result = AgentResult(
        text="Taskflow is a background task orchestration service and job queue.",
        finish_reason="done",
        turns=2,
    )
    tools = [ToolCall(id="c1", name="list_files", arguments={})]
    eval_res = evaluate_task_1(good_result, tools)
    assert eval_res.passed
    assert eval_res.score == 1.0

    # Fail case: wrong content
    bad_result = AgentResult(
        text="This is an unrelated recipe website.",
        finish_reason="done",
        turns=1,
    )
    eval_bad = evaluate_task_1(bad_result, tools)
    assert not eval_bad.passed
    assert eval_bad.score == 0.0

    # Partial case: limits exceeded
    long_result = AgentResult(
        text="Taskflow is a task orchestration background service.",
        finish_reason="done",
        turns=8,  # Max 6
    )
    eval_long = evaluate_task_1(long_result, tools)
    assert not eval_long.passed
    assert eval_long.score == 0.5


def test_evaluate_task_2():
    # Pass case
    good_text = (
        "Here are the functions:\n"
        "- handle_task_create in tasks.py\n"
        "- handle_task_update in tasks.py\n"
        "- handle_login in auth.py\n"
        "- handle_logout in auth.py\n"
        "- handle_webhook_event in webhooks.py\n"
        "- handle_health_check in health.py\n"
    )
    res = AgentResult(text=good_text, finish_reason="done", turns=2)
    tools = [ToolCall(id="c1", name="search_files", arguments={"pattern": "def handle_"})]
    eval_res = evaluate_task_2(res, tools)
    assert eval_res.passed
    assert eval_res.score == 1.0

    # Partial case: only 3 found
    partial_text = "Found handle_login, handle_logout, handle_health_check."
    res_partial = AgentResult(text=partial_text, finish_reason="done", turns=2)
    eval_partial = evaluate_task_2(res_partial, tools)
    assert not eval_partial.passed
    assert eval_partial.score == 0.5


def test_evaluate_task_3():
    # Pass case
    good_text = (
        "DATABASE_URL: sqlite db\n"
        "PORT: 8080\n"
        "TIMEOUT_SECONDS: 30s\n"
        "MAX_RETRIES: 3\n"
        "DEBUG: false\n"
        "WORKER_THREADS: 4\n"
        "LOG_LEVEL: INFO\n"
    )
    res = AgentResult(text=good_text, finish_reason="done", turns=2)
    tools = [ToolCall(id="c1", name="read_file", arguments={"path": "config.py"})]
    eval_res = evaluate_task_3(res, tools)
    assert eval_res.passed
    assert eval_res.score == 1.0

    # Too many read_file calls on config.py
    excessive_tools = [
        ToolCall(id="c1", name="read_file", arguments={"path": "config.py"}),
        ToolCall(id="c2", name="read_file", arguments={"path": "config.py"}),
        ToolCall(id="c3", name="read_file", arguments={"path": "config.py"}),
    ]
    eval_excessive = evaluate_task_3(res, excessive_tools)
    assert not eval_excessive.passed
    assert eval_excessive.score == 0.5


def test_evaluate_task_4():
    # Pass case
    good_text = (
        "fetch_user is called in app.py, tasks.py, auth.py, webhooks.py, and billing.py."
    )
    res = AgentResult(text=good_text, finish_reason="done", turns=2)
    tools = [ToolCall(id="c1", name="search_files", arguments={"pattern": "fetch_user("})]
    eval_res = evaluate_task_4(res, tools)
    assert eval_res.passed
    assert eval_res.score == 1.0

    # Decoy detection note
    decoy_text = good_text + " Note that notifier.py calls fetch_user_profile."
    res_decoy = AgentResult(text=decoy_text, finish_reason="done", turns=2)
    eval_decoy = evaluate_task_4(res_decoy, tools)
    assert eval_decoy.passed
    assert any("notifier.py" in d for d in eval_decoy.details)


def test_validation_runner_with_fake_provider(tmp_path: Path):
    fixture_dir = Path("tests/fixtures/sample_repo").resolve()

    def make_agent(root: Path, task: ValidationTask) -> Agent:
        guard = WorkspaceGuard(root)
        registry = create_default_registry(guard=guard)
        policy = PermissionPolicy()
        executor = ToolExecutor(registry=registry, policy=policy, guard=guard)

        task_responses: dict[int, list] = {
            1: [
                Message(
                    role="assistant",
                    content="",
                    tool_calls=[ToolCall(id="c1", name="list_files", arguments={"path": "."})],
                ),
                Message(
                    role="assistant",
                    content="Taskflow is a background task orchestration and job service.",
                ),
            ],
            2: [
                Message(
                    role="assistant",
                    content="",
                    tool_calls=[
                        ToolCall(id="c2", name="search_files", arguments={"pattern": "def handle_"})
                    ],
                ),
                Message(
                    role="assistant",
                    content=(
                        "Found handle_* functions:\n"
                        "- handle_task_create in tasks.py\n"
                        "- handle_task_update in tasks.py\n"
                        "- handle_login in auth.py\n"
                        "- handle_logout in auth.py\n"
                        "- handle_webhook_event in webhooks.py\n"
                        "- handle_health_check in health.py\n"
                    ),
                ),
            ],
            3: [
                Message(
                    role="assistant",
                    content="",
                    tool_calls=[
                        ToolCall(id="c3", name="read_file", arguments={"path": "config.py"})
                    ],
                ),
                Message(
                    role="assistant",
                    content=(
                        "Settings:\n"
                        "- DATABASE_URL: sqlite db\n"
                        "- PORT: 8080\n"
                        "- TIMEOUT_SECONDS: 30s\n"
                        "- MAX_RETRIES: 3\n"
                        "- DEBUG: false\n"
                        "- WORKER_THREADS: 4\n"
                        "- LOG_LEVEL: INFO\n"
                    ),
                ),
            ],
            4: [
                Message(
                    role="assistant",
                    content="",
                    tool_calls=[
                        ToolCall(id="c4", name="search_files", arguments={"pattern": "fetch_user("})
                    ],
                ),
                Message(
                    role="assistant",
                    content=(
                        "Calls to fetch_user found in app.py, tasks.py, "
                        "auth.py, webhooks.py, and billing.py."
                    ),
                ),
            ],
        }

        provider = FakeProvider(responses=task_responses[task.id])
        return Agent(provider=provider, executor=executor, workspace_root=root)

    runner = ValidationRunner(agent_factory=make_agent, fixture_dir=fixture_dir)
    results = runner.run_all(task_ids=[1, 2, 3, 4])

    assert len(results) == 4
    for r in results:
        assert r.passed
        assert r.score == 1.0
        assert r.wall_time_s >= 0.0

    table = runner.format_results_table(results)
    assert "Total Score: 4.0/4" in table
    assert "PASS" in table
