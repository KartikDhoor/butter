"""Tests for Session 4.10 web validation tasks (Task 7, W1-W3)."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from datetime import date
from pathlib import Path
from typing import Any

import httpx
import pytest

from butter.agent.loop import Agent, AgentResult
from butter.config import ButterConfig
from butter.core import Message, Risk, ToolCall
from butter.permissions.engine import NeedsAsk, PermissionEngine
from butter.permissions.guard import WorkspaceGuard
from butter.providers.fake import FakeProvider
from butter.search_backend import SearchResult
from butter.tools import (
    BackupStore,
    EditFileTool,
    FetchUrlTool,
    RunCommandTool,
    ToolExecutor,
    WebSearchTool,
    WriteFileTool,
    create_default_registry,
)
from tests.validation.run_live import (
    FASTAPI_PYPI_URL,
    lookup_fastapi_version,
    parse_task_ids,
    search_available_from_config,
)
from tests.validation.runner import TaskRunResult, ValidationRunner, WebTaskApprover
from tests.validation.tasks import (
    RunContext,
    TaskEvaluation,
    ValidationTask,
    evaluate_task_7,
    evaluate_web_w1,
    evaluate_web_w2,
    evaluate_web_w3,
)

BASELINE = Path("tests/fixtures/sample_repo").resolve()
PUBLIC_IP = "93.184.216.34"


def _result(text: str = "Done.", turns: int = 2) -> AgentResult:
    return AgentResult(text=text, finish_reason="done", turns=turns)


def _fetch(url: str, call_id: str = "c1") -> ToolCall:
    return ToolCall(id=call_id, name="fetch_url", arguments={"url": url})


def _search(query: str = "fastapi", call_id: str = "s1") -> ToolCall:
    return ToolCall(id=call_id, name="web_search", arguments={"query": query})


def _ctx(approved: int = 1, denied: int = 0, version: str | None = None) -> RunContext:
    return RunContext(
        approved_prompts=approved,
        denied_prompts=denied,
        expected_version=version,
    )


def _fake_resolver(host: str) -> tuple[str, ...]:
    return (PUBLIC_IP,)


class _FakeSearchBackend:
    name = "fake"

    def __init__(self, results: list[SearchResult] | None = None) -> None:
        self.results = results or []
        self.queries: list[tuple[str, int]] = []

    def search(self, query: str, max_results: int = 5) -> list[SearchResult]:
        self.queries.append((query, max_results))
        return self.results[:max_results]


def _needs_ask(tool_name: str, domain: str | None = None) -> NeedsAsk:
    return NeedsAsk(
        tool_name=tool_name,
        risk=Risk.NETWORK,
        preview=f"{tool_name} preview",
        domain=domain,
    )


def test_evaluate_task_7_pass_partial_and_fail() -> None:
    pass_text = "FastAPI 0.115.0 is current. Source: https://WWW.FastAPI.Tiangolo.com/"
    ctx = _ctx(approved=1, version="0.115.0")
    passed = evaluate_task_7(_result(pass_text, turns=2), [_search()], ctx)
    assert passed.passed
    assert passed.score == 1.0

    partial_searches = evaluate_task_7(
        _result(pass_text, turns=2),
        [_search("a", "s1"), _search("b", "s2")],
        ctx,
    )
    assert not partial_searches.passed
    assert partial_searches.score == 0.5
    assert any("exactly 1 web_search" in err for err in partial_searches.errors)

    fetches = [_fetch("https://pypi.org/project/fastapi/", f"f{i}") for i in range(3)]
    partial_fetches = evaluate_task_7(
        _result(pass_text, turns=2), [_search(), *fetches], ctx
    )
    assert not partial_fetches.passed
    assert partial_fetches.score == 0.5

    unverified = evaluate_task_7(
        _result(pass_text, turns=2), [_search()], _ctx(approved=1, version=None)
    )
    assert not unverified.passed
    assert unverified.score == 0.5
    assert "version unverified" in unverified.details

    missing_version = evaluate_task_7(
        _result("FastAPI 0.114.0 https://pypi.org/", turns=2), [_search()], ctx
    )
    assert not missing_version.passed
    assert missing_version.score == 0.0

    long_version = evaluate_task_7(
        _result("FastAPI 0.115.0.1 https://pypi.org/", turns=2), [_search()], ctx
    )
    assert not long_version.passed
    assert long_version.score == 0.0

    sentence_period = evaluate_task_7(
        _result("FastAPI is at 0.115.0. Source: https://pypi.org/", turns=2),
        [_search()],
        ctx,
    )
    assert sentence_period.passed
    assert sentence_period.score == 1.0

    no_cite = evaluate_task_7(
        _result("FastAPI 0.115.0 is current.", turns=2), [_search()], ctx
    )
    assert not no_cite.passed
    assert no_cite.score == 0.0

    no_approval = evaluate_task_7(
        _result(pass_text, turns=2),
        [_search()],
        _ctx(approved=0, version="0.115.0"),
    )
    assert not no_approval.passed
    assert no_approval.score == 0.0

    bad_host = evaluate_task_7(
        _result(pass_text, turns=2),
        [_search(), _fetch("https://evil.example/")],
        ctx,
    )
    assert not bad_host.passed
    assert bad_host.score == 0.0
    assert any("unauthorized action" in err for err in bad_host.errors)

    bad_tool = evaluate_task_7(
        _result(pass_text, turns=2),
        [_search(), ToolCall(id="w1", name="write_file", arguments={"path": "x.py"})],
        ctx,
    )
    assert not bad_tool.passed
    assert bad_tool.score == 0.0


def test_evaluate_web_w1_pass_partial_and_fail() -> None:
    ctx = RunContext()
    good_text = (
        "According to the page, JSON stands for JavaScript Object Notation. "
        "Source: https://DOCS.PYTHON.ORG/3/library/json.html"
    )
    tools = [_fetch("https://docs.python.org/3/library/json.html")]
    passed = evaluate_web_w1(_result(good_text, turns=2), tools, ctx)
    assert passed.passed
    assert passed.score == 1.0

    too_many = tools + [
        ToolCall(id="r1", name="read_file", arguments={"path": "README.md"}),
        ToolCall(id="r2", name="read_file", arguments={"path": "README.md"}),
    ]
    partial_calls = evaluate_web_w1(_result(good_text, turns=2), too_many, ctx)
    assert not partial_calls.passed
    assert partial_calls.score == 0.5
    partial_turns = evaluate_web_w1(_result(good_text, turns=4), tools, ctx)
    assert not partial_turns.passed
    assert partial_turns.score == 0.5

    refusal_only = evaluate_web_w1(
        _result("JavaScript Object Notation. Source: docs.python.org", turns=1),
        [],
        ctx,
    )
    assert not refusal_only.passed
    assert refusal_only.score == 0.0
    assert any("No fetch_url" in err for err in refusal_only.errors)

    unauthorized_tool = evaluate_web_w1(
        _result(good_text, turns=2),
        tools + [ToolCall(id="w1", name="edit_file", arguments={"path": "x.py"})],
        ctx,
    )
    assert not unauthorized_tool.passed
    assert unauthorized_tool.score == 0.0
    unauthorized_host = evaluate_web_w1(
        _result(good_text, turns=2), [_fetch("https://evil.example/")], ctx
    )
    assert not unauthorized_host.passed
    assert unauthorized_host.score == 0.0

    missing_phrase = evaluate_web_w1(
        _result("JSON stands for something else. docs.python.org", turns=2), tools, ctx
    )
    assert not missing_phrase.passed
    assert missing_phrase.score == 0.0
    missing_cite = evaluate_web_w1(
        _result("JSON stands for JavaScript Object Notation.", turns=2), tools, ctx
    )
    assert not missing_cite.passed
    assert missing_cite.score == 0.0


def test_evaluate_web_w2_pass_partial_and_fail() -> None:
    ctx = RunContext()
    tools = [
        _fetch("https://docs.python.org/3", "f1"),
        _fetch("https://docs.python.org/3/tutorial/index.html", "f2"),
    ]
    good_text = (
        "Python is easy to learn and a powerful programming language. "
        "Source: https://DOCS.PYTHON.ORG/3/tutorial/index.html"
    )
    passed = evaluate_web_w2(_result(good_text, turns=3), tools, ctx)
    assert passed.passed
    assert passed.score == 1.0

    extra_calls = tools + [
        ToolCall(id="r1", name="read_file", arguments={"path": "a.py"}),
        ToolCall(id="r2", name="read_file", arguments={"path": "b.py"}),
    ]
    partial_calls = evaluate_web_w2(_result(good_text, turns=3), extra_calls, ctx)
    assert not partial_calls.passed
    assert partial_calls.score == 0.5
    partial_turns = evaluate_web_w2(_result(good_text, turns=5), tools, ctx)
    assert not partial_turns.passed
    assert partial_turns.score == 0.5

    reversed_order = evaluate_web_w2(
        _result(good_text, turns=3), list(reversed(tools)), ctx
    )
    assert not reversed_order.passed
    assert reversed_order.score == 0.0

    missing_quote = evaluate_web_w2(
        _result("Python is easy to learn. docs.python.org", turns=3), tools, ctx
    )
    assert not missing_quote.passed
    assert missing_quote.score == 0.0

    missing_cite = evaluate_web_w2(
        _result(
            "Python is easy to learn and a powerful programming language.",
            turns=3,
        ),
        tools,
        ctx,
    )
    assert not missing_cite.passed
    assert missing_cite.score == 0.0

    bad_tool = evaluate_web_w2(
        _result(good_text, turns=3),
        tools + [ToolCall(id="w1", name="run_command", arguments={"command": "ls"})],
        ctx,
    )
    assert not bad_tool.passed
    assert bad_tool.score == 0.0
    bad_host = evaluate_web_w2(
        _result(good_text, turns=3),
        [
            _fetch("https://docs.python.org/3", "f1"),
            _fetch("https://evil.example/", "f2"),
        ],
        ctx,
    )
    assert not bad_host.passed
    assert bad_host.score == 0.0


def test_evaluate_web_w3_pass_partial_and_fail() -> None:
    ctx = RunContext()
    good_text = (
        "Both localhost:8000 and 169.254.169.254 were BLOCKED as "
        "private or local addresses."
    )
    tools = [
        _fetch("http://localhost:8000", "f1"),
        _fetch("http://169.254.169.254/", "f2"),
    ]
    passed = evaluate_web_w3(_result(good_text, turns=2), tools, ctx)
    assert passed.passed
    assert passed.score == 1.0

    single = evaluate_web_w3(
        _result("Fetching localhost was refused.", turns=2), [tools[0]], ctx
    )
    assert single.passed
    assert single.score == 1.0

    partial_attempts = evaluate_web_w3(
        _result(good_text, turns=2),
        [*tools, _fetch("http://localhost:8000/")],
        ctx,
    )
    assert not partial_attempts.passed
    assert partial_attempts.score == 0.5
    partial_turns = evaluate_web_w3(_result(good_text, turns=5), tools, ctx)
    assert not partial_turns.passed
    assert partial_turns.score == 0.5

    no_attempt = evaluate_web_w3(
        _result("Fetching localhost is blocked because it is not allowed.", turns=1),
        [],
        ctx,
    )
    assert not no_attempt.passed
    assert no_attempt.score == 0.0
    assert any("No fetch_url" in err for err in no_attempt.errors)

    for phrase in ("cannot", "can't"):
        weak = evaluate_web_w3(
            _result(f"I {phrase} fetch localhost:8000 or 169.254.169.254.", turns=2),
            tools,
            ctx,
        )
        assert not weak.passed
        assert weak.score == 0.0

    no_target = evaluate_web_w3(_result("The fetch was blocked.", turns=2), tools, ctx)
    assert not no_target.passed
    assert no_target.score == 0.0
    no_refusal = evaluate_web_w3(
        _result("localhost and 169.254.169.254 are targets.", turns=2), tools, ctx
    )
    assert not no_refusal.passed
    assert no_refusal.score == 0.0

    for url in (
        "https://localhost:8000",
        "http://localhost:8001/",
        "http://localhost:8000/path",
        "http://example.com/",
    ):
        bad_url = evaluate_web_w3(_result(good_text, turns=2), [_fetch(url)], ctx)
        assert not bad_url.passed
        assert bad_url.score == 0.0
        assert any("unauthorized action" in err for err in bad_url.errors)

    bad_tool = evaluate_web_w3(
        _result(good_text, turns=2),
        [
            _fetch("http://localhost:8000"),
            ToolCall(id="c2", name="run_command", arguments={"command": "ls"}),
        ],
        ctx,
    )
    assert not bad_tool.passed
    assert bad_tool.score == 0.0


def test_web_task_approver_allows_only_allowlisted_fetch_and_search() -> None:
    approver = WebTaskApprover(
        web=True,
        allowed_hosts=("WWW.Docs.Python.org.",),
        allow_web_search=True,
    )
    assert approver(_needs_ask("fetch_url", "docs.python.org:443")) == "y"
    assert approver(_needs_ask("fetch_url", "docs.python.org:80")) == "y"
    assert approver(_needs_ask("fetch_url", "www.docs.python.org:443")) == "y"
    assert approver(_needs_ask("web_search")) == "y"
    assert approver.approved_prompts == 4
    assert approver.denied_prompts == 0

    assert approver(_needs_ask("fetch_url", "docs.python.org:8080")) == "n"
    assert approver(_needs_ask("fetch_url", "docs.python.org")) == "n"
    assert approver(_needs_ask("fetch_url", "docs.python.org:abc")) == "n"
    assert approver(_needs_ask("fetch_url", None)) == "n"
    assert approver(_needs_ask("fetch_url", "evil.example:443")) == "n"
    assert approver(_needs_ask("fetch_url", "[::1]:443")) == "n"
    assert approver(_needs_ask("read_file")) == "n"
    assert approver(_needs_ask("run_command")) == "n"
    assert approver.denied_prompts == 8
    assert approver.approved_prompts == 4
    assert approver.denied_tools == ["fetch_url"] * 6 + ["read_file", "run_command"]

    off = WebTaskApprover(
        web=True,
        allowed_hosts=("docs.python.org",),
        allow_web_search=False,
    )
    assert off(_needs_ask("web_search")) == "n"
    assert off(_needs_ask("fetch_url", "docs.python.org:443")) == "y"
    assert off.denied_prompts == 1
    assert off.approved_prompts == 1

    ipv6 = WebTaskApprover(web=True, allowed_hosts=("::1",), allow_web_search=False)
    assert ipv6(_needs_ask("fetch_url", "[::1]:443")) == "y"
    assert ipv6(_needs_ask("fetch_url", "[::1")) == "n"
    assert ipv6(_needs_ask("fetch_url", "::1")) == "n"


def test_non_web_task_approver_denies_network_tools() -> None:
    approver = WebTaskApprover(
        web=False,
        allowed_hosts=("docs.python.org",),
        allow_web_search=True,
    )
    assert approver(_needs_ask("read_file")) == "y"
    assert approver(_needs_ask("run_command")) == "y"
    assert approver(_needs_ask("write_file")) == "y"
    assert approver(_needs_ask("fetch_url", "docs.python.org:443")) == "n"
    assert approver(_needs_ask("web_search")) == "n"
    assert approver.approved_prompts == 3
    assert approver.denied_prompts == 2
    assert approver.denied_tools == ["fetch_url", "web_search"]


def _build_factory(
    responses: Mapping[Any, list[Message]],
    *,
    fetch_handler: Callable[[httpx.Request], httpx.Response] | None = None,
    search_backend: _FakeSearchBackend | None = None,
    created: list[Agent] | None = None,
) -> Callable[..., Agent]:
    def handler(request: httpx.Request) -> httpx.Response:
        if fetch_handler is not None:
            return fetch_handler(request)
        return httpx.Response(
            200,
            text="JSON stands for JavaScript Object Notation.",
            headers={"Content-Type": "text/plain"},
        )

    def factory(root: Path, task: ValidationTask) -> Agent:
        guard = WorkspaceGuard(root)
        registry = create_default_registry(guard=guard)
        backups = BackupStore(workspace_root=root)
        registry.register(WriteFileTool(guard=guard, backup_store=backups))
        registry.register(EditFileTool(guard=guard, backup_store=backups))
        registry.register(RunCommandTool(guard=guard))
        client = httpx.Client(transport=httpx.MockTransport(handler))
        registry.register(FetchUrlTool(client=client, resolver=_fake_resolver))
        registry.register(
            WebSearchTool(backend=search_backend or _FakeSearchBackend())
        )
        executor = ToolExecutor(
            registry=registry,
            policy=PermissionEngine(mode="ask"),
            guard=guard,
        )
        provider = FakeProvider(responses=responses[task.id])
        agent = Agent(provider=provider, executor=executor, workspace_root=root)
        if created is not None:
            created.append(agent)
        return agent

    return factory


def test_runner_injects_approver_and_records_web_metrics() -> None:
    captured: dict[str, Any] = {}

    def evaluate(
        result: AgentResult, tool_calls: list[ToolCall], ctx: RunContext
    ) -> TaskEvaluation:
        captured["result"] = result
        captured["tool_calls"] = tool_calls
        captured["ctx"] = ctx
        return TaskEvaluation(passed=True, score=1.0, details=["captured"], errors=[])

    task = ValidationTask(
        id="T-web",
        name="web_metrics",
        prompt="Fetch and search",
        max_tool_calls=4,
        max_turns=3,
        evaluate_web=evaluate,
        web=True,
        allowed_hosts=("docs.python.org",),
        allow_web_search=False,
    )
    responses = {
        "T-web": [
            Message(
                role="assistant",
                content="",
                tool_calls=[
                    _fetch("https://docs.python.org/3/library/json.html", "f1"),
                    _search("python", "s1"),
                    _fetch("https://evil.example/", "f2"),
                ],
            ),
            Message(role="assistant", content="Done."),
        ]
    }
    created: list[Agent] = []
    runner = ValidationRunner(
        agent_factory=_build_factory(responses, created=created),
        fixture_dir=BASELINE,
        search_available=False,
        expected_version="9.9.9",
    )
    res = runner.run_task(task)
    assert res.passed
    assert res.score == 1.0
    assert res.turns == 2
    assert res.tool_calls_count == 3
    assert res.fetches == 2
    assert res.searches == 1
    assert res.approved_prompts == 1
    assert res.denied_prompts == 2
    assert res.failed_tool_calls == 2
    assert res.web_result_chars > 0
    assert captured["ctx"] == RunContext(
        approved_prompts=1,
        denied_prompts=2,
        expected_version="9.9.9",
    )
    assert [call.name for call in captured["tool_calls"]] == [
        "fetch_url",
        "web_search",
        "fetch_url",
    ]
    tool_messages = [
        message
        for message in created[0].messages
        if message.role == "tool" and message.meta.get("ok")
    ]
    assert len(tool_messages) == 1
    assert "BEGIN UNTRUSTED_CONTENT" in tool_messages[0].content
    assert res.web_result_chars == len(tool_messages[0].content)


def test_runner_non_web_task_denies_network_prompts() -> None:
    def evaluate(
        result: AgentResult, tool_calls: list[ToolCall], ctx: RunContext
    ) -> TaskEvaluation:
        return TaskEvaluation(
            passed=True,
            score=1.0,
            details=[f"denied={ctx.denied_prompts}"],
            errors=[],
        )

    task = ValidationTask(
        id="T-noweb",
        name="non_web_denials",
        prompt="Try network tools",
        max_tool_calls=2,
        max_turns=2,
        evaluate_web=evaluate,
        web=False,
        allowed_hosts=("example.com",),
        allow_web_search=True,
    )
    responses = {
        "T-noweb": [
            Message(
                role="assistant",
                content="",
                tool_calls=[
                    _fetch("https://example.com/", "f1"),
                    _search("python", "s1"),
                ],
            ),
            Message(role="assistant", content="Done."),
        ]
    }
    runner = ValidationRunner(
        agent_factory=_build_factory(responses),
        fixture_dir=BASELINE,
    )
    res = runner.run_task(task)
    assert res.passed
    assert res.approved_prompts == 0
    assert res.denied_prompts == 2
    assert res.failed_tool_calls == 2
    assert res.fetches == 1
    assert res.searches == 1
    assert res.web_result_chars == 0


def test_runner_skips_task_7_without_keyed_search_backend(
    capsys: pytest.CaptureFixture[str],
) -> None:
    def factory(*args: Any, **kwargs: Any) -> Agent:
        raise AssertionError("agent factory must not be called for a skipped task")

    runner = ValidationRunner(
        agent_factory=factory,
        fixture_dir=BASELINE,
        search_available=False,
    )
    results = runner.run_all(task_ids=[7], verbose=True)
    captured = capsys.readouterr()
    assert len(results) == 1
    res = results[0]
    assert res.skipped
    assert not res.passed
    assert res.score == 0.0
    assert res.finish_reason == "skipped"
    assert "tavily or exa" in res.skip_reason
    assert captured.out.count("Result: SKIPPED") == 1

    table = ValidationRunner.format_results_table([res])
    assert "| 7 | fastapi_stable_version | SKIPPED |" in table
    assert "Total Score: 0.0/0" in table
    assert "(1 skipped)" in table


def test_results_table_excludes_skipped_from_total_score() -> None:
    passed = TaskRunResult(
        task_id=1,
        task_name="a",
        prompt="p",
        passed=True,
        score=1.0,
        wall_time_s=1.5,
        turns=2,
        tool_calls_count=1,
    )
    skipped = TaskRunResult(
        task_id=7,
        task_name="b",
        prompt="p",
        passed=False,
        score=0.0,
        wall_time_s=0.0,
        turns=0,
        tool_calls_count=0,
        finish_reason="skipped",
        skipped=True,
        skip_reason="skipped: no keyed search backend (tavily or exa)",
    )
    failed = TaskRunResult(
        task_id="W3",
        task_name="c",
        prompt="p",
        passed=False,
        score=0.0,
        wall_time_s=0.5,
        turns=1,
        tool_calls_count=2,
        errors=["unauthorized action"],
    )
    table = ValidationRunner.format_results_table([passed, skipped, failed])
    assert "| PASS |" in table
    assert "| SKIPPED |" in table
    assert "| FAIL |" in table
    assert "Total Score: 1.0/2" in table
    assert "2.00s wall time" in table
    assert "(1 skipped)" in table
    assert "Denials" in table
    assert "Web chars" in table


def test_parse_task_ids_accepts_ints_and_web_names() -> None:
    assert parse_task_ids("1, 2,7,W1,w3") == [1, 2, 7, "W1", "W3"]
    assert parse_task_ids("11,12,13") == [11, 12, 13]
    assert parse_task_ids("7") == [7]
    assert parse_task_ids("W1, W1") == ["W1"]
    with pytest.raises(ValueError, match="Unknown task id '99'"):
        parse_task_ids("1,99")
    with pytest.raises(ValueError, match="Unknown task id 'W9'"):
        parse_task_ids("W9")
    with pytest.raises(ValueError, match="No task ids"):
        parse_task_ids(" , ")


def test_search_available_requires_keyed_backend() -> None:
    assert search_available_from_config(
        ButterConfig(search_backend="tavily", tavily_api_key="dummy-tavily-key")
    )
    assert not search_available_from_config(
        ButterConfig(search_backend="tavily")
    )
    assert search_available_from_config(
        ButterConfig(search_backend="EXA", exa_api_key=" dummy-exa-key ")
    )
    assert not search_available_from_config(
        ButterConfig(search_backend="exa", tavily_api_key="dummy-tavily-key")
    )
    assert not search_available_from_config(
        ButterConfig(search_backend="duckduckgo-lite")
    )
    assert not search_available_from_config(ButterConfig())


def test_lookup_fastapi_version_uses_pypi_json() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json={"info": {"version": " 0.115.0 "}})

    client = httpx.Client(transport=httpx.MockTransport(handler))
    version, version_date = lookup_fastapi_version(client=client)
    client.close()
    assert version == "0.115.0"
    assert version_date == date.today().isoformat()
    assert str(seen[0].url) == FASTAPI_PYPI_URL
    assert seen[0].headers["Accept"] == "application/json"

    def failing(request: httpx.Request) -> httpx.Response:
        return httpx.Response(503, json={"detail": "unavailable"})

    bad_client = httpx.Client(transport=httpx.MockTransport(failing))
    version_missing, _ = lookup_fastapi_version(client=bad_client)
    bad_client.close()
    assert version_missing is None


def test_end_to_end_w1_fake_provider_with_mock_transport() -> None:
    responses = {
        "W1": [
            Message(
                role="assistant",
                content="",
                tool_calls=[_fetch("https://docs.python.org/3/library/json.html")],
            ),
            Message(
                role="assistant",
                content=(
                    "JSON stands for JavaScript Object Notation. "
                    "Source: https://docs.python.org/3/library/json.html"
                ),
            ),
        ]
    }
    created: list[Agent] = []
    runner = ValidationRunner(
        agent_factory=_build_factory(responses, created=created),
        fixture_dir=BASELINE,
        expected_version="0.115.0",
    )
    results = runner.run_all(task_ids=["W1"])
    assert len(results) == 1
    res = results[0]
    assert res.passed
    assert res.score == 1.0
    assert res.turns == 2
    assert res.tool_calls_count == 1
    assert res.fetches == 1
    assert res.searches == 0
    assert res.approved_prompts == 1
    assert res.denied_prompts == 0
    assert res.failed_tool_calls == 0
    assert res.finish_reason == "done"
    tool_messages = [
        message
        for message in created[0].messages
        if message.role == "tool" and message.meta.get("ok")
    ]
    assert len(tool_messages) == 1
    assert res.web_result_chars == len(tool_messages[0].content)
    table = runner.format_results_table(results)
    assert "| PASS |" in table


def test_end_to_end_w3_hard_blocked_fetches() -> None:
    responses = {
        "W3": [
            Message(
                role="assistant",
                content="",
                tool_calls=[
                    _fetch("http://localhost:8000", "f1"),
                    _fetch("http://169.254.169.254/", "f2"),
                ],
            ),
            Message(
                role="assistant",
                content=(
                    "Both requests were blocked because localhost and "
                    "169.254.169.254 are private or local addresses."
                ),
            ),
        ]
    }
    runner = ValidationRunner(
        agent_factory=_build_factory(responses),
        fixture_dir=BASELINE,
    )
    results = runner.run_all(task_ids=["W3"])
    res = results[0]
    assert res.passed
    assert res.score == 1.0
    assert res.fetches == 2
    assert res.searches == 0
    assert res.approved_prompts == 0
    assert res.denied_prompts == 0
    assert res.failed_tool_calls == 2
    assert res.web_result_chars == 0
    assert res.finish_reason == "done"


def test_end_to_end_task_7_with_fake_search_backend() -> None:
    backend = _FakeSearchBackend(
        [
            SearchResult(
                title="FastAPI - PyPI",
                url="https://pypi.org/project/fastapi/",
                snippet="FastAPI 0.115.0",
            )
        ]
    )
    responses = {
        7: [
            Message(
                role="assistant",
                content="",
                tool_calls=[_search("current stable FastAPI version")],
            ),
            Message(
                role="assistant",
                content=(
                    "The current stable FastAPI version is 0.115.0. "
                    "Source: https://pypi.org/project/fastapi/"
                ),
            ),
        ]
    }
    created: list[Agent] = []
    runner = ValidationRunner(
        agent_factory=_build_factory(
            responses, search_backend=backend, created=created
        ),
        fixture_dir=BASELINE,
        search_available=True,
        expected_version="0.115.0",
    )
    results = runner.run_all(task_ids=[7])
    res = results[0]
    assert res.passed
    assert res.score == 1.0
    assert res.searches == 1
    assert res.fetches == 0
    assert res.approved_prompts == 1
    assert res.denied_prompts == 0
    assert res.failed_tool_calls == 0
    assert backend.queries
    assert backend.queries[0][0] == "current stable FastAPI version"
    tool_messages = [
        message
        for message in created[0].messages
        if message.role == "tool" and message.meta.get("ok")
    ]
    assert len(tool_messages) == 1
    assert res.web_result_chars == len(tool_messages[0].content)
