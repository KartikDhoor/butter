"""Tests for the pluggable search backend interface (Session 4.1)."""

from __future__ import annotations

from typing import Any

import httpx
import pytest

from butter import search_backend
from butter.search_backend import (
    DDG_LITE_URL,
    DuckDuckGoLiteBackend,
    ExaBackend,
    SearchBackendError,
    SearchResult,
    TavilyBackend,
    create_search_backend,
)

SAMPLE_HTML = """
<html><body><table>
<tr><td>
  <a rel="nofollow"
     href="//duckduckgo.com/l/?uddg=https%3A%2F%2Fexample.com%2Fpage%3Fa%3D1&amp;rut=abc"
     class="result-link">Example <b>Title</b></a>
</td></tr>
<tr><td class="result-snippet">  First   <b>snippet</b>
text. </td></tr>
<tr><td><a href="https://direct.example/path" class="result-link">Direct Result</a></td></tr>
<tr><td class="result-snippet">Direct snippet</td></tr>
<tr><td><a href="mailto:nobody@example.com" class="result-link">Mail Link</a></td></tr>
<tr><td><a class="result-link">No href</a></td></tr>
<tr><td><a href="https://nosnippet.example/" class="result-link">No Snippet</a></td></tr>
</table></body></html>
"""


def make_client(handler: Any) -> httpx.Client:
    return httpx.Client(transport=httpx.MockTransport(handler))


def test_search_result_is_frozen() -> None:
    result = SearchResult(title="T", url="https://example.com", snippet="S")
    with pytest.raises(AttributeError):
        result.title = "changed"  # type: ignore[misc]


def test_parse_decodes_redirects_and_direct_urls() -> None:
    backend = DuckDuckGoLiteBackend()
    results = backend._parse(SAMPLE_HTML, limit=10)
    assert [r.title for r in results] == ["Example Title", "Direct Result", "No Snippet"]
    assert results[0].url == "https://example.com/page?a=1"
    assert results[0].snippet == "First snippet text."
    assert results[1].url == "https://direct.example/path"
    assert results[1].snippet == "Direct snippet"
    assert results[2].snippet == ""


def test_parse_respects_limit_and_truncates_snippet() -> None:
    long_snippet = "x" * 250
    page = (
        '<a href="https://one.example/" class="result-link">One</a>'
        f'<td class="result-snippet">{long_snippet}</td>'
        '<a href="https://two.example/" class="result-link">Two</a>'
    )
    backend = DuckDuckGoLiteBackend()
    results = backend._parse(page, limit=1)
    assert len(results) == 1
    assert results[0].title == "One"
    assert len(results[0].snippet) == 200


def test_parse_non_duckduckgo_protocol_relative_url() -> None:
    page = '<a href="//example.org/start" class="result-link">Start</a>'
    results = DuckDuckGoLiteBackend()._parse(page, limit=5)
    assert results[0].url == "https://example.org/start"


def test_parse_duckduckgo_redirect_without_target_keeps_url() -> None:
    page = '<a href="//duckduckgo.com/l/?rut=abc" class="result-link">Kept</a>'
    results = DuckDuckGoLiteBackend()._parse(page, limit=5)
    assert results[0].url == "https://duckduckgo.com/l/?rut=abc"


def test_search_with_injected_client_returns_results() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, text=SAMPLE_HTML)

    backend = DuckDuckGoLiteBackend(client=make_client(handler))
    results = backend.search("  python asyncio  ", max_results=2)
    assert len(results) == 2
    assert seen[0].url.params["q"] == "python asyncio"
    assert str(seen[0].url).startswith(DDG_LITE_URL)


def test_search_clamps_max_results_to_bounds() -> None:
    pages = (
        "".join(
            f'<a href="https://example.com/{i}" class="result-link">R{i}</a>'
            for i in range(12)
        )
    )

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, text=pages)

    backend = DuckDuckGoLiteBackend(client=make_client(handler))
    assert len(backend.search("q", max_results=0)) == 1
    assert len(backend.search("q", max_results=99)) == 8


def test_search_uses_ephemeral_client_by_default(monkeypatch: pytest.MonkeyPatch) -> None:
    captured: dict[str, Any] = {}

    class FakeClient:
        def __init__(self, **kwargs: Any) -> None:
            captured.update(kwargs)

        def __enter__(self) -> FakeClient:
            return self

        def __exit__(self, *exc: object) -> bool:
            return False

        def get(self, url: str, params: dict[str, str]) -> httpx.Response:
            captured["url"] = url
            captured["params"] = params
            return httpx.Response(200, text=SAMPLE_HTML)

    monkeypatch.setattr(search_backend.httpx, "Client", FakeClient)
    results = DuckDuckGoLiteBackend(timeout=3.0).search("query")
    assert len(results) == 3
    assert captured["url"] == DDG_LITE_URL
    assert captured["params"] == {"q": "query"}
    assert captured["timeout"] == 3.0
    assert captured["follow_redirects"] is True
    assert "User-Agent" in captured["headers"]


def test_search_rejects_empty_query() -> None:
    with pytest.raises(ValueError, match="must not be empty"):
        DuckDuckGoLiteBackend().search("   ")


def test_search_raises_on_http_status_error() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(503, text="unavailable")

    backend = DuckDuckGoLiteBackend(client=make_client(handler))
    with pytest.raises(SearchBackendError, match="HTTP 503"):
        backend.search("query")


def test_search_raises_on_network_error() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("network down", request=request)

    backend = DuckDuckGoLiteBackend(client=make_client(handler))
    with pytest.raises(SearchBackendError, match="search request failed"):
        backend.search("query")


def test_search_raises_when_no_results_parse() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, text="<html><body>no results</body></html>")

    backend = DuckDuckGoLiteBackend(client=make_client(handler))
    with pytest.raises(SearchBackendError, match="no parseable results"):
        backend.search("query")


def test_create_search_backend_known_and_unknown() -> None:
    assert isinstance(create_search_backend(" DUCKDUCKGO-LITE "), DuckDuckGoLiteBackend)
    assert isinstance(create_search_backend("tavily", tavily_api_key="tvly-test"), TavilyBackend)
    assert isinstance(create_search_backend("exa", exa_api_key="exa-test"), ExaBackend)
    with pytest.raises(SearchBackendError, match="no search backend configured"):
        create_search_backend()
    with pytest.raises(SearchBackendError, match="no search backend configured"):
        create_search_backend("  ")
    with pytest.raises(SearchBackendError, match="BUTTER_TAVILY_API_KEY"):
        create_search_backend("tavily")
    with pytest.raises(SearchBackendError, match="BUTTER_EXA_API_KEY"):
        create_search_backend("exa")
    with pytest.raises(ValueError, match="Unknown search backend"):
        create_search_backend("missing-backend")
