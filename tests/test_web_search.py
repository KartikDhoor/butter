"""Tests for Session 4.2: Tavily/Exa backends, [web] config, and web_search."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import httpx
import pytest

from butter import cli as cli_mod
from butter import search_backend
from butter.cli import build_agent
from butter.config import format_config_table, load_config
from butter.core import Message, Risk, ToolCall
from butter.permissions.engine import NeedsAsk, PermissionEngine
from butter.permissions.guard import WorkspaceGuard
from butter.providers import FakeProvider
from butter.search_backend import (
    EXA_URL,
    TAVILY_URL,
    ExaBackend,
    SearchBackendError,
    SearchResult,
    TavilyBackend,
)
from butter.tools import ToolExecutor, ToolRegistry, WebSearchTool


def make_client(handler: Any) -> httpx.Client:
    return httpx.Client(transport=httpx.MockTransport(handler))


class FakeBackend:
    """In-memory SearchBackend for tool and pipeline tests."""

    def __init__(
        self,
        results: list[SearchResult] | None = None,
        error: Exception | None = None,
    ) -> None:
        self.name = "tavily"
        self.results = results or []
        self.error = error
        self.calls: list[tuple[str, int]] = []

    def search(self, query: str, max_results: int = 5) -> list[SearchResult]:
        self.calls.append((query, max_results))
        if self.error is not None:
            raise self.error
        return self.results


# ---------------------------------------------------------------------------
# Tavily backend
# ---------------------------------------------------------------------------


def test_tavily_success_request_and_parse() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(
            200,
            json={
                "query": "python",
                "results": [
                    {
                        "title": "Python Docs",
                        "url": "https://docs.python.org",
                        "content": "  First\n  snippet  " + "x" * 250,
                    },
                    "not-a-dict",
                    {"title": 123, "url": "https://second.example", "content": None},
                    {"title": "No URL"},
                ],
            },
        )

    backend = TavilyBackend("tvly-secret", client=make_client(handler))
    results = backend.search("  python  ", max_results=5)
    assert len(results) == 2
    assert results[0].title == "Python Docs"
    assert results[0].url == "https://docs.python.org"
    assert results[0].snippet.startswith("First snippet")
    assert len(results[0].snippet) == 200
    assert results[1] == SearchResult(title="", url="https://second.example", snippet="")

    request = seen[0]
    assert request.method == "POST"
    assert str(request.url) == TAVILY_URL
    assert request.headers["Authorization"] == "Bearer tvly-secret"
    assert request.headers["Content-Type"] == "application/json"
    payload = __import__("json").loads(request.content)
    assert payload == {"query": "python", "max_results": 5}


def test_tavily_clamps_results_and_rejects_empty_query() -> None:
    payloads: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        payloads.append(__import__("json").loads(request.content))
        results = [
            {"title": f"R{i}", "url": f"https://example.com/{i}", "content": "s"}
            for i in range(10)
        ]
        return httpx.Response(200, json={"results": results})

    backend = TavilyBackend("tvly-secret", client=make_client(handler))
    assert len(backend.search("q", max_results=0)) == 1
    assert len(backend.search("q", max_results=99)) == 8
    assert [p["max_results"] for p in payloads] == [1, 8]
    with pytest.raises(ValueError, match="must not be empty"):
        backend.search("   ")
    with pytest.raises(SearchBackendError, match="BUTTER_TAVILY_API_KEY"):
        TavilyBackend("   ")


def test_tavily_uses_ephemeral_client_by_default(monkeypatch: pytest.MonkeyPatch) -> None:
    captured: dict[str, Any] = {}

    class FakeClient:
        def __init__(self, **kwargs: Any) -> None:
            captured.update(kwargs)

        def __enter__(self) -> FakeClient:
            return self

        def __exit__(self, *exc: object) -> bool:
            return False

        def post(
            self,
            url: str,
            json: dict[str, Any],
            headers: dict[str, str],
        ) -> httpx.Response:
            captured["url"] = url
            captured["json"] = json
            captured["headers"] = headers
            return httpx.Response(
                200,
                json={"results": [{"title": "T", "url": "https://e.example", "content": "s"}]},
            )

    monkeypatch.setattr(search_backend.httpx, "Client", FakeClient)
    results = TavilyBackend("tvly-secret", timeout=3.0).search("query")
    assert len(results) == 1
    assert captured["url"] == TAVILY_URL
    assert captured["json"] == {"query": "query", "max_results": 5}
    assert captured["headers"]["Authorization"] == "Bearer tvly-secret"
    assert captured["timeout"] == 3.0
    assert captured["follow_redirects"] is True


@pytest.mark.parametrize(
    "status,headers,expected,env_hint",
    [
        (401, {}, "Tavily rejected the API key (HTTP 401)", "BUTTER_TAVILY_API_KEY"),
        (403, {}, "Tavily rejected the API key (HTTP 403)", "tavily_api_key"),
        (402, {}, "Tavily account is out of credits (HTTP 402)", None),
        (429, {"Retry-After": "7"}, "Retry after 7 seconds", None),
        (429, {}, "Tavily rate limit exceeded (HTTP 429)", None),
        (500, {}, "Tavily server error (HTTP 500)", None),
        (503, {}, "Tavily server error (HTTP 503)", None),
        (400, {}, "Tavily rejected the request (HTTP 400)", None),
        (432, {}, "Tavily plan usage limit reached (HTTP 432)", None),
        (433, {}, "Tavily pay-as-you-go limit reached (HTTP 433)", None),
        (434, {}, "Tavily rejected the request (HTTP 434)", None),
    ],
)
def test_tavily_http_errors_are_clear_and_never_include_key(
    status: int,
    headers: dict[str, str],
    expected: str,
    env_hint: str | None,
) -> None:
    planted = "plain-secret-tavily-key-987"
    seen_auth: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen_auth.append(request.headers["Authorization"])
        return httpx.Response(status, headers=headers, json={"detail": {"error": planted}})

    backend = TavilyBackend(planted, client=make_client(handler))
    with pytest.raises(SearchBackendError) as exc_info:
        backend.search("query")
    message = str(exc_info.value)
    assert expected in message
    assert planted not in message
    assert seen_auth == [f"Bearer {planted}"]
    if env_hint is not None:
        assert env_hint in message


def test_backends_network_timeout_and_malformed_json() -> None:
    def timeout_handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("slow", request=request)

    backend = TavilyBackend("k", client=make_client(timeout_handler))
    with pytest.raises(SearchBackendError, match="timed out"):
        backend.search("q")

    def connect_handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("offline", request=request)

    planted = "plain-secret-connect-key-987"
    backend = TavilyBackend(planted, client=make_client(connect_handler))
    with pytest.raises(SearchBackendError, match="search request failed") as exc_info:
        backend.search("q")
    assert planted not in str(exc_info.value)

    def text_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, text="not json")

    backend = TavilyBackend("k", client=make_client(text_handler))
    with pytest.raises(SearchBackendError, match="malformed JSON"):
        backend.search("q")

    def list_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=["not", "an", "object"])

    backend = ExaBackend("k", client=make_client(list_handler))
    with pytest.raises(SearchBackendError, match="expected an object"):
        backend.search("q")

    def shape_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"results": "not-a-list"})

    backend = ExaBackend("k", client=make_client(shape_handler))
    with pytest.raises(SearchBackendError, match="missing results list"):
        backend.search("q")


# ---------------------------------------------------------------------------
# Exa backend
# ---------------------------------------------------------------------------


def test_exa_success_request_and_parse() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(
            200,
            json={
                "results": [
                    {
                        "title": "Exa Result",
                        "url": "https://exa.example",
                        "highlights": ["first highlight", "second highlight"],
                    },
                    {
                        "title": "Text Fallback",
                        "url": "https://text.example",
                        "highlights": [],
                        "text": "  fallback\n text  " + "y" * 250,
                    },
                    {
                        "title": 42,
                        "url": "https://mixed.example",
                        "highlights": "not-a-list",
                        "text": "fallback text",
                    },
                    {
                        "title": "Mixed Highlights",
                        "url": "https://mixed2.example",
                        "highlights": ["ok", 123],
                    },
                    {"title": "Empty", "url": "https://empty.example"},
                    "not-a-dict",
                    {"title": "No URL"},
                ]
            },
        )

    backend = ExaBackend("exa-secret", client=make_client(handler))
    results = backend.search("  exa query  ", max_results=8)
    assert len(results) == 5
    assert results[0] == SearchResult(
        title="Exa Result",
        url="https://exa.example",
        snippet="first highlight second highlight",
    )
    assert results[1].snippet.startswith("fallback text")
    assert len(results[1].snippet) == 200
    assert results[2] == SearchResult(
        title="", url="https://mixed.example", snippet="fallback text"
    )
    assert results[3].snippet == "ok"
    assert results[4].snippet == ""

    request = seen[0]
    assert request.method == "POST"
    assert str(request.url) == EXA_URL
    assert request.headers["x-api-key"] == "exa-secret"
    assert request.headers["Content-Type"] == "application/json"
    payload = __import__("json").loads(request.content)
    assert payload == {
        "query": "exa query",
        "numResults": 8,
        "type": "lite",
        "contents": {"highlights": True},
    }


def test_exa_clamps_results_empty_results_and_errors() -> None:
    payloads: list[dict[str, Any]] = []
    empty = {"value": False}

    def handler(request: httpx.Request) -> httpx.Response:
        payloads.append(__import__("json").loads(request.content))
        if empty["value"]:
            return httpx.Response(200, json={"results": []})
        results = [
            {"title": f"R{i}", "url": f"https://example.com/{i}", "highlights": ["s"]}
            for i in range(10)
        ]
        return httpx.Response(200, json={"results": results})

    backend = ExaBackend("exa-secret", client=make_client(handler))
    assert len(backend.search("q", max_results=0)) == 1
    assert len(backend.search("q", max_results=99)) == 8
    assert [p["numResults"] for p in payloads] == [1, 8]
    with pytest.raises(ValueError, match="must not be empty"):
        backend.search("   ")
    empty["value"] = True
    assert backend.search("q") == []
    with pytest.raises(SearchBackendError, match="BUTTER_EXA_API_KEY"):
        ExaBackend("  ")


def test_exa_auth_error_names_exa_settings() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(403, json={"error": "bad key"})

    backend = ExaBackend("exa-secret", client=make_client(handler))
    with pytest.raises(SearchBackendError) as exc_info:
        backend.search("q")
    message = str(exc_info.value)
    assert "Exa rejected the API key (HTTP 403)" in message
    assert "BUTTER_EXA_API_KEY" in message
    assert "exa_api_key" in message
    assert "exa-secret" not in message


# ---------------------------------------------------------------------------
# web_search tool
# ---------------------------------------------------------------------------


def test_web_search_preview_shows_exact_query_and_backend() -> None:
    tool = WebSearchTool(search_backend="tavily")
    preview = tool.preview({"query": "exact query with spaces"})
    assert "backend: tavily" in preview
    assert "query: exact query with spaces" in preview

    unconfigured = WebSearchTool()
    assert "backend: none (not configured)" in unconfigured.preview({"query": "q"})


def test_web_search_execute_formats_numbered_results() -> None:
    backend = FakeBackend(
        results=[
            SearchResult("Title One", "https://one.example", "  snippet\n text  "),
            SearchResult("", "https://two.example", "z" * 250),
        ]
    )
    tool = WebSearchTool(search_backend="tavily", backend=backend)
    result = tool.execute({"query": "  exact query  ", "max_results": 5})
    assert result.ok is True
    lines = result.output.splitlines()
    assert lines[0] == "1. Title One [one.example]"
    assert lines[1] == "   https://one.example"
    assert lines[2] == "   snippet text"
    assert lines[3] == "2. (untitled) [two.example]"
    assert lines[4] == "   https://two.example"
    assert len(lines[5].strip()) == 200
    assert backend.calls == [("exact query", 5)]


def test_web_search_execute_empty_query_clamps_and_empty_results() -> None:
    backend = FakeBackend(results=[])
    tool = WebSearchTool(backend=backend)

    empty = tool.execute({"query": "   "})
    assert empty.ok is False
    assert "must not be empty" in empty.output

    tool.execute({"query": "q", "max_results": 0})
    tool.execute({"query": "q", "max_results": 99})
    assert [call[1] for call in backend.calls] == [1, 8]

    no_hits = tool.execute({"query": "q"})
    assert no_hits.ok is True
    assert "No search results found for query: q" in no_hits.output


def test_web_search_unconfigured_and_missing_key_errors() -> None:
    unconfigured = WebSearchTool().execute({"query": "q"})
    assert unconfigured.ok is False
    assert "web_search is not ready" in unconfigured.output
    assert "search_backend" in unconfigured.output
    assert "BUTTER_TAVILY_API_KEY" in unconfigured.output

    missing_tavily = WebSearchTool(search_backend="tavily").execute({"query": "q"})
    assert missing_tavily.ok is False
    assert "BUTTER_TAVILY_API_KEY" in missing_tavily.output
    assert "tavily_api_key" in missing_tavily.output

    missing_exa = WebSearchTool(search_backend="exa").execute({"query": "q"})
    assert missing_exa.ok is False
    assert "BUTTER_EXA_API_KEY" in missing_exa.output
    assert "exa_api_key" in missing_exa.output

    unknown = WebSearchTool(search_backend="nope").execute({"query": "q"})
    assert unknown.ok is False
    assert "Unknown search backend" in unknown.output


def test_web_search_backend_error_and_value_error() -> None:
    tool = WebSearchTool(
        search_backend="tavily",
        backend=FakeBackend(error=SearchBackendError("boom")),
    )
    failed = tool.execute({"query": "q"})
    assert failed.ok is False
    assert "web_search failed: boom" in failed.output
    assert "Configure another backend" in failed.output

    tool2 = WebSearchTool(
        search_backend="tavily",
        backend=FakeBackend(error=ValueError("bad value")),
    )
    failed2 = tool2.execute({"query": "q"})
    assert failed2.ok is False
    assert "web_search failed: bad value" in failed2.output


def test_web_search_secrets_property() -> None:
    tool = WebSearchTool(
        search_backend="tavily",
        tavily_api_key="tav-secret",
        exa_api_key="exa-secret",
    )
    assert tool.secrets == ("tav-secret", "exa-secret")
    assert WebSearchTool(tavily_api_key="", exa_api_key="").secrets == ()


def test_web_search_pipeline_prompts_with_exact_query_and_backend() -> None:
    backend = FakeBackend(results=[SearchResult("Result", "https://e.example", "snip")])
    tool = WebSearchTool(search_backend="tavily", backend=backend)
    registry = ToolRegistry()
    registry.register(tool)
    engine = PermissionEngine(mode="ask")
    asks: list[NeedsAsk] = []

    def prompt(ask: NeedsAsk) -> str:
        asks.append(ask)
        return "y"

    executor = ToolExecutor(
        registry=registry,
        policy=engine,
        guard=WorkspaceGuard(root=Path.cwd()),
        prompt_fn=prompt,  # type: ignore[arg-type]
    )
    result = executor.run(
        ToolCall(id="c1", name="web_search", arguments={"query": "exact query", "max_results": 2})
    )
    assert result.ok is True
    assert len(asks) == 1
    assert asks[0].risk == Risk.NETWORK
    assert asks[0].options == ("y", "n", "e", "x")
    assert "backend: tavily" in asks[0].preview
    assert "query: exact query" in asks[0].preview
    assert backend.calls == [("exact query", 2)]
    assert executor.audit_log[-1].decision is not None
    assert executor.audit_log[-1].decision.reason == "user-allowed: once"

    record = engine.record("a", tool)
    assert record.allowed is True
    assert record.remember is False
    assert isinstance(engine.decide(tool, {"query": "again"}), NeedsAsk)


def test_web_search_pipeline_denies_without_calling_backend() -> None:
    backend = FakeBackend()
    tool = WebSearchTool(search_backend="tavily", backend=backend)
    registry = ToolRegistry()
    registry.register(tool)
    executor = ToolExecutor(
        registry=registry,
        policy=PermissionEngine(mode="ask"),
        guard=WorkspaceGuard(root=Path.cwd()),
        prompt_fn=lambda _ask: "n",
    )
    result = executor.run("web_search", {"query": "exact query"})
    assert result.ok is False
    assert "Permission denied" in result.output
    assert backend.calls == []


@pytest.mark.parametrize("backend_name", ["tavily", "exa"])
def test_web_search_pipeline_denial_makes_zero_http_requests(backend_name: str) -> None:
    request_count = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        request_count["n"] += 1
        return httpx.Response(
            200,
            json={
                "results": [
                    {
                        "title": "T",
                        "url": "https://e.example",
                        "content": "s",
                        "highlights": ["s"],
                    }
                ]
            },
        )

    backend: Any = (
        TavilyBackend("tvly-secret", client=make_client(handler))
        if backend_name == "tavily"
        else ExaBackend("exa-secret", client=make_client(handler))
    )
    tool = WebSearchTool(search_backend=backend_name, backend=backend)
    registry = ToolRegistry()
    registry.register(tool)

    def run_with(answer: str) -> Any:
        executor = ToolExecutor(
            registry=registry,
            policy=PermissionEngine(mode="ask"),
            guard=WorkspaceGuard(root=Path.cwd()),
            prompt_fn=lambda _ask: answer,
        )
        return executor.run("web_search", {"query": "exact query"})

    denied = run_with("n")
    assert denied.ok is False
    assert "Permission denied" in denied.output
    assert request_count["n"] == 0

    allowed = run_with("y")
    assert allowed.ok is True
    assert request_count["n"] == 1


@pytest.mark.parametrize("flag", ["offline", "no_web"])
def test_web_search_hidden_and_blocked_when_offline_or_no_web(
    tmp_path: Path, flag: str
) -> None:
    provider = FakeProvider(
        responses=[
            Message(
                role="assistant",
                content="",
                tool_calls=[
                    ToolCall(id="c1", name="web_search", arguments={"query": "butter"})
                ],
            ),
            "done",
        ]
    )
    agent = build_agent(
        workspace_path=tmp_path,
        provider=provider,
        prompt_fn=lambda _ask: "y",
        **{flag: True},
    )
    visible = [tool.name for tool in agent._visible_tools()]
    assert "web_search" not in visible
    result = agent.run("search the web")
    assert result.finish_reason == "done"
    tool_messages = [m for m in result.messages if m.role == "tool"]
    assert tool_messages
    label = "--offline" if flag == "offline" else "--no-web"
    assert f"Network tool 'web_search' is disabled in this session ({label})." in (
        tool_messages[0].content
    )


def test_web_search_visible_online_and_prompts_preview(tmp_path: Path) -> None:
    provider = FakeProvider(
        responses=[
            Message(
                role="assistant",
                content="",
                tool_calls=[
                    ToolCall(id="c1", name="web_search", arguments={"query": "exact query"})
                ],
            ),
            "done",
        ]
    )
    asks: list[NeedsAsk] = []

    def prompt(ask: NeedsAsk) -> str:
        asks.append(ask)
        return "n"

    agent = build_agent(
        workspace_path=tmp_path,
        provider=provider,
        prompt_fn=prompt,  # type: ignore[arg-type]
    )
    assert "web_search" in [tool.name for tool in agent._visible_tools()]
    result = agent.run("search the web")
    assert result.finish_reason == "done"
    written_tools = provider.recorded_calls[0].tools or []
    assert "web_search" in [getattr(tool, "name", None) for tool in written_tools]
    assert len(asks) == 1
    assert "backend: none (not configured)" in asks[0].preview
    assert "query: exact query" in asks[0].preview
    tool_messages = [m for m in result.messages if m.role == "tool"]
    assert "Permission denied" in tool_messages[0].content


# ---------------------------------------------------------------------------
# Config and CLI key masking
# ---------------------------------------------------------------------------


def test_load_config_web_section_and_env(tmp_path: Path) -> None:
    g_dir = tmp_path / "global"
    g_dir.mkdir()
    (g_dir / "config.toml").write_text(
        '[web]\nsearch_backend = "tavily"\n'
        'tavily_api_key = "global-tav"\nexa_api_key = "global-exa"\n',
        encoding="utf-8",
    )
    ws = tmp_path / "ws"
    (ws / ".butter").mkdir(parents=True)
    (ws / ".butter" / "config.toml").write_text(
        '[web]\nsearch_backend = "exa"\n',
        encoding="utf-8",
    )
    loaded = load_config(
        workspace_root=ws,
        global_config_dir=g_dir,
        env={"BUTTER_TAVILY_API_KEY": "env-tav", "BUTTER_EXA_API_KEY": "env-exa"},
    )
    assert loaded.config.search_backend == "exa"
    assert loaded.sources["search_backend"].startswith("project (")
    assert loaded.config.tavily_api_key == "env-tav"
    assert loaded.sources["tavily_api_key"] == "env (BUTTER_TAVILY_API_KEY)"
    assert loaded.config.exa_api_key == "env-exa"
    assert loaded.sources["exa_api_key"] == "env (BUTTER_EXA_API_KEY)"


def test_load_config_web_section_json(tmp_path: Path) -> None:
    ws = tmp_path / "ws"
    (ws / ".butter").mkdir(parents=True)
    (ws / ".butter" / "config.json").write_text(
        '{"web": {"search_backend": "tavily", "tavily_api_key": "json-key"}}',
        encoding="utf-8",
    )
    loaded = load_config(workspace_root=ws, global_config_dir=tmp_path / "g", env={})
    assert loaded.config.search_backend == "tavily"
    assert loaded.config.tavily_api_key == "json-key"
    assert loaded.sources["search_backend"].startswith("project (")


def test_format_config_table_redacts_search_keys() -> None:
    planted_tavily = "plain-secret-tav-4242"
    planted_exa = "plain-secret-exa-4242"
    table = format_config_table(
        load_config(
            workspace_root=None,
            global_config_dir=None,
            env={
                "BUTTER_TAVILY_API_KEY": planted_tavily,
                "BUTTER_EXA_API_KEY": planted_exa,
            },
        )
    )
    assert planted_tavily not in table
    assert planted_exa not in table
    assert table.count("***REDACTED***") >= 2


def _run_cli_search_leak_case(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
    *,
    backend_name: str,
    planted_key: str,
    use_env: bool,
) -> tuple[str, Path]:
    ws = tmp_path / "ws"
    (ws / ".butter").mkdir(parents=True)
    home = tmp_path / "home"
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    monkeypatch.delenv("BUTTER_TAVILY_API_KEY", raising=False)
    monkeypatch.delenv("BUTTER_EXA_API_KEY", raising=False)
    if use_env:
        env_name = (
            "BUTTER_TAVILY_API_KEY" if backend_name == "tavily" else "BUTTER_EXA_API_KEY"
        )
        monkeypatch.setenv(env_name, planted_key)
        config_text = f'[web]\nsearch_backend = "{backend_name}"\n'
    else:
        config_text = (
            f'[web]\nsearch_backend = "{backend_name}"\n'
            f'{backend_name}_api_key = "{planted_key}"\n'
        )
    (ws / ".butter" / "config.toml").write_text(config_text, encoding="utf-8")

    class FakeHTTPClient:
        def __init__(self, **kwargs: Any) -> None:
            self.kwargs = kwargs

        def __enter__(self) -> FakeHTTPClient:
            return self

        def __exit__(self, *exc: object) -> bool:
            return False

        def post(
            self,
            url: str,
            json: dict[str, Any],
            headers: dict[str, str],
        ) -> httpx.Response:
            if backend_name == "tavily":
                return httpx.Response(
                    200,
                    json={
                        "results": [
                            {"title": "Result", "url": "https://example.com", "content": "snip"}
                        ]
                    },
                )
            return httpx.Response(
                200,
                json={
                    "results": [
                        {"title": "Result", "url": "https://example.com", "highlights": ["snip"]}
                    ]
                },
            )

    monkeypatch.setattr(search_backend.httpx, "Client", FakeHTTPClient)
    provider = FakeProvider(
        responses=[
            Message(
                role="assistant",
                content="",
                tool_calls=[
                    ToolCall(id="c1", name="web_search", arguments={"query": "exact query"})
                ],
            ),
            "done",
        ]
    )
    monkeypatch.setattr(cli_mod, "OllamaProvider", lambda *a, **k: provider)
    original_build_agent = cli_mod.build_agent

    def fake_build_agent(**kwargs: Any) -> Any:
        kwargs["prompt_fn"] = lambda _ask: "y"
        return original_build_agent(**kwargs)

    monkeypatch.setattr(cli_mod, "build_agent", fake_build_agent)
    inputs = iter(["/config", "search the web", "exit"])
    monkeypatch.setattr("builtins.input", lambda _prompt="": next(inputs))
    rc = cli_mod.main(
        ["--workspace", str(ws), "--model", "qwen2.5-coder:3b", "--verbose", "chat"]
    )
    assert rc == 0
    out = capsys.readouterr()
    combined = out.out + out.err
    assert planted_key not in combined
    assert "***REDACTED***" in combined
    assert "search_backend" in combined
    log_dir = ws / ".butter" / "log"
    log_files = [p for p in log_dir.glob("*") if p.is_file()]
    assert log_files
    for path in log_files:
        content = path.read_text(encoding="utf-8", errors="ignore")
        assert planted_key not in content
    return combined, ws


def test_cli_main_tavily_env_key_never_leaks(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    out, _ws = _run_cli_search_leak_case(
        monkeypatch,
        capsys,
        tmp_path,
        backend_name="tavily",
        planted_key="plain-secret-tav-4242",
        use_env=True,
    )
    assert "env (BUTTER_TAVILY_API_KEY)" in out
    assert "[tool] web_search(query='exact query')" in out


def test_cli_main_exa_config_key_never_leaks(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    out, _ws = _run_cli_search_leak_case(
        monkeypatch,
        capsys,
        tmp_path,
        backend_name="exa",
        planted_key="plain-secret-exa-4242",
        use_env=False,
    )
    assert "[tool] web_search(query='exact query')" in out
    assert "project (" in out
