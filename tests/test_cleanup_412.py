"""Tests for Session 4.12 buffer/cleanup fixes and session coverage."""

from __future__ import annotations

from pathlib import Path

import httpx
import pytest
from openai import APIConnectionError, APITimeoutError

from butter.agent.loop import AgentResult
from butter.core import Message, ToolCall
from butter.errors import format_user_error
from butter.providers.base import ProviderUnavailable
from butter.providers.ollama import OllamaConnectionError
from butter.providers.openai_compat import _map_openai_error
from butter.session.jsonl import count_records, read_session, record_to_message
from butter.session.store import SessionStore
from tests.validation.runner import ValidationRunner
from tests.validation.tasks import VALIDATION_TASKS, RunContext


def test_ollama_not_running_does_not_repeat_ollama_serve() -> None:
    """When the exception already mentions 'ollama serve', do not duplicate the hint."""
    exc = OllamaConnectionError(
        "Cannot reach Ollama at http://127.0.0.1:59999. "
        "Start it with 'ollama serve' or open the Ollama app."
    )
    msg = format_user_error(exc)
    assert msg.lower().count("ollama serve") == 1


def test_openai_compat_only_refused_connection_is_not_retryable() -> None:
    """Only a refused connection is non-retryable; DNS, reset, and timeout stay retryable."""
    req = httpx.Request("POST", "http://127.0.0.1:59999/v1/chat/completions")
    base_url = "http://127.0.0.1:59999/v1"

    def _map_connection(
        message: str, cause: Exception | None = None
    ) -> ProviderUnavailable:
        conn = APIConnectionError(message=message, request=req)
        if cause is not None:
            conn.__cause__ = cause
        mapped = _map_openai_error(conn, base_url, "qwen2.5-coder:3b")
        assert isinstance(mapped, ProviderUnavailable)
        return mapped

    refused = _map_connection("Connection error.", httpx.ConnectError("Connection refused"))
    assert refused.retryable is False
    assert _map_connection("Connection refused").retryable is False

    dns = _map_connection(
        "Connection error.",
        httpx.ConnectError("[Errno -2] Name or service not known"),
    )
    assert dns.retryable is True

    reset = _map_connection(
        "Connection error.",
        httpx.ConnectError("Connection reset by peer"),
    )
    assert reset.retryable is True

    timeout_err = _map_openai_error(
        APITimeoutError(request=req),
        base_url,
        "qwen2.5-coder:3b",
    )
    assert isinstance(timeout_err, ProviderUnavailable)
    assert timeout_err.retryable is True


def test_w3_evaluator_lists_all_unauthorized_tools() -> None:
    """W3 evaluator lists every unauthorized action in order without changing score."""
    task = next(t for t in VALIDATION_TASKS if t.id == "W3")
    calls = [
        ToolCall(id="c1", name="list_files", arguments={}),
        ToolCall(id="c2", name="run_command", arguments={"command": "echo hi"}),
        ToolCall(id="c3", name="fetch_url", arguments={"url": "https://example.com"}),
    ]
    res = AgentResult(text="blocked", finish_reason="done", turns=2, tool_calls_count=3)
    assert task.evaluate_web is not None
    ev = task.evaluate_web(res, calls, RunContext())
    assert not ev.passed
    assert ev.score == 0.0
    assert ev.errors == [
        "unauthorized action: list_files, run_command, fetch_url(https://example.com)"
    ]


def test_validation_runner_prints_failed_tool_snippet_and_saves_logs(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """ValidationRunner prints first 200 masked chars of failed tool output and copies logs."""
    from butter.cli import build_agent
    from butter.providers.fake import FakeProvider

    fixture = tmp_path / "fixture"
    fixture.mkdir()
    (fixture / "hello.txt").write_text("hi\n", encoding="utf-8")

    fake = FakeProvider(
        responses=[
            Message(
                role="assistant",
                content="",
                tool_calls=[
                    ToolCall(
                        id="c1",
                        name="read_file",
                        arguments={"path": "missing_secret_sk-1234567890abcdef.txt"},
                    )
                ],
            ),
            Message(role="assistant", content="Done."),
        ]
    )
    log_dir = tmp_path / "saved_logs"
    runner = ValidationRunner(
        agent_factory=lambda root, _task: build_agent(
            workspace_path=root, provider=fake, prompt_fn=None
        ),
        fixture_dir=fixture,
        log_dir=log_dir,
    )
    task = VALIDATION_TASKS[0]
    runner.run_task(task, verbose=True)
    out = capsys.readouterr().out
    assert "ok=False" in out
    assert "File not found" in out
    saved = list(log_dir.rglob("*.jsonl"))
    assert saved, "Expected audit log to be preserved in log_dir"


def test_jsonl_record_validation_and_corrupt_midfile_coverage(tmp_path: Path) -> None:
    """Cover record_to_message error branches, mid-file corruption backup, and count_records."""
    with pytest.raises(ValueError, match="unknown record type"):
        record_to_message({"type": "bogus"})
    with pytest.raises(ValueError, match="tool_calls is not a list"):
        record_to_message({"type": "assistant", "tool_calls": "bad"})
    with pytest.raises(ValueError, match="tool call record is invalid"):
        record_to_message({"type": "assistant", "tool_calls": [{}]})
    with pytest.raises(ValueError, match="content is not a string"):
        record_to_message({"type": "user", "content": 123})
    with pytest.raises(ValueError, match="meta is not a dict"):
        record_to_message({"type": "user", "content": "ok", "meta": "bad"})

    p = tmp_path / "sess.jsonl"
    p.write_text(
        '{"_header": true, "id": "s1", "workspace": "w", "created_at": "t"}\n'
        "\n"
        '{"type": "user", "content": "hello"}\n'
        "{corrupt mid-file line\n"
        '{"type": "assistant", "content": "world"}\n',
        encoding="utf-8",
    )
    assert count_records(p) == 4
    loaded = read_session(p)
    assert loaded.corrupt_path is not None
    assert loaded.corrupt_path.exists()
    assert any("Stopped at a bad record" in n for n in loaded.notices)


def test_session_store_find_and_workspace_edge_cases(tmp_path: Path) -> None:
    """Cover SessionStore.find_session_ids and session_workspace edge branches."""
    store = SessionStore(workspace=tmp_path)
    assert store.find_session_ids("s") == []

    store.sessions_dir.mkdir(parents=True, exist_ok=True)
    (store.sessions_dir / "s1.jsonl").write_text("{bad json\n", encoding="utf-8")
    (store.sessions_dir / "s2.json").write_text("[]", encoding="utf-8")
    (store.sessions_dir / "s3.json.tmp").write_text("[]", encoding="utf-8")
    assert store.find_session_ids("s") == ["s1", "s2"]
    assert store.session_workspace("s1") == ""
    assert store.session_workspace("s2") == str(tmp_path.resolve())


@pytest.mark.parametrize(
    "tool_name, output",
    [
        (
            "web_search",
            "web_search failed: Tavily rejected the request (HTTP 400). "
            "Configure another backend under [web] search_backend or try again.",
        ),
        ("fetch_url", "The server returned an error (HTTP 503). Try again later."),
        (
            "fetch_url",
            "The request was refused or the page was not found (HTTP 404) "
            "for https://example.com/missing.",
        ),
        (
            "fetch_url",
            "Request timed out after 15 seconds while fetching https://example.com/.",
        ),
    ],
)
def test_hints_web_backend_failures_get_query_url_hint(tool_name: str, output: str) -> None:
    """web_search/fetch_url backend failures get the query/URL hint, not workspace files."""
    from butter.core import ToolResult
    from butter.tools.hints import inject_error_hint

    res = ToolResult(ok=False, output=output)
    out = inject_error_hint(res, tool_name=tool_name).output
    assert "check workspace files" not in out.lower()
    assert "Check the query or URL and try again." in out


@pytest.mark.parametrize(
    "tool_name, output",
    [
        (
            "fetch_url",
            "Blocked address: refused: private or local address; "
            "Butter cannot fetch http://localhost:8000",
        ),
        (
            "fetch_url",
            "refused: private or local address; Butter cannot fetch http://169.254.169.254/",
        ),
        (
            "fetch_url",
            "Redirect stopped: the page redirected to a different host.\n"
            "Target URL: https://other.example/page\n"
            "No request was made to that host. Call fetch_url again with this URL if you want "
            "to fetch it.",
        ),
        (
            "fetch_url",
            "Redirect stopped: the page redirected to a different host. "
            "The redirect target was refused: Refused URL: scheme 'ftp' is not allowed. "
            "Call fetch_url again with a valid target URL if you want to fetch it.",
        ),
        (
            "web_search",
            "Network tool 'web_search' is disabled in this session (--offline).",
        ),
        (
            "fetch_url",
            "Network tool 'fetch_url' is disabled in this session (--no-web).",
        ),
    ],
)
def test_hints_web_refusals_do_not_get_query_url_hint(tool_name: str, output: str) -> None:
    """Private-address, cross-host redirect, and offline refusals keep the generic hint."""
    from butter.core import ToolResult
    from butter.tools.hints import inject_error_hint

    res = ToolResult(ok=False, output=output)
    out = inject_error_hint(res, tool_name=tool_name).output
    assert "Check the query or URL" not in out
    assert "Verify tool arguments against schema" in out
