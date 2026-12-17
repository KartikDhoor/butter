"""Pluggable search backend interface and default no-key backend (Session 4.1).

Implements Part 2 T7 (web_search backend isolation) and Part 3 Section 24.3
(open technical question on the no-key search backend). The backend decision is
recorded in docs/adr/ADR-12-search-backend.md.
"""

from __future__ import annotations

import html
from dataclasses import dataclass
from typing import Protocol
from urllib.parse import parse_qs, urlparse

import httpx
from bs4 import BeautifulSoup

DEFAULT_MAX_RESULTS = 5
MAX_RESULTS_LIMIT = 8
SNIPPET_LIMIT = 200
DDG_LITE_URL = "https://lite.duckduckgo.com/lite/"
USER_AGENT = "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"


class SearchBackendError(RuntimeError):
    """Raised when a search backend cannot return results."""


@dataclass(frozen=True)
class SearchResult:
    """One search hit returned by a search backend."""

    title: str
    url: str
    snippet: str


class SearchBackend(Protocol):
    """Interface every search backend implements (Part 2 T7)."""

    name: str

    def search(self, query: str, max_results: int = DEFAULT_MAX_RESULTS) -> list[SearchResult]:
        """Return up to max_results hits for query."""
        ...


def _decode_result_url(href: str) -> str:
    """Decode a DuckDuckGo Lite redirect URL to its target URL."""
    raw = html.unescape(href.strip())
    if raw.startswith("//"):
        raw = "https:" + raw
    parsed = urlparse(raw)
    if parsed.netloc.endswith("duckduckgo.com") and parsed.path.startswith("/l/"):
        target = parse_qs(parsed.query).get("uddg")
        if target:
            return target[0]
    return raw


class DuckDuckGoLiteBackend:
    """No-key backend that parses the DuckDuckGo Lite HTML search page."""

    name = "duckduckgo-lite"

    def __init__(self, client: httpx.Client | None = None, timeout: float = 15.0) -> None:
        self._client = client
        self._timeout = timeout

    def search(self, query: str, max_results: int = DEFAULT_MAX_RESULTS) -> list[SearchResult]:
        """Fetch and parse DuckDuckGo Lite results for query."""
        clean_query = query.strip()
        if not clean_query:
            raise ValueError("search query must not be empty")
        limit = max(1, min(max_results, MAX_RESULTS_LIMIT))
        headers = {"User-Agent": USER_AGENT}
        try:
            if self._client is None:
                with httpx.Client(
                    timeout=self._timeout,
                    headers=headers,
                    follow_redirects=True,
                ) as client:
                    response = client.get(DDG_LITE_URL, params={"q": clean_query})
            else:
                response = self._client.get(
                    DDG_LITE_URL,
                    params={"q": clean_query},
                    headers=headers,
                )
        except httpx.HTTPError as exc:
            raise SearchBackendError(f"search request failed: {exc}") from exc

        if response.status_code != 200:
            raise SearchBackendError(
                f"search backend returned HTTP {response.status_code}"
            )

        results = self._parse(response.text, limit)
        if not results:
            raise SearchBackendError("search backend returned no parseable results")
        return results

    def _parse(self, page: str, limit: int) -> list[SearchResult]:
        """Parse DuckDuckGo Lite HTML into SearchResult entries."""
        soup = BeautifulSoup(page, "html.parser")
        results: list[SearchResult] = []
        for link in soup.select("a.result-link"):
            href = link.get("href")
            if not isinstance(href, str):
                continue
            url = _decode_result_url(href)
            if not url.startswith(("http://", "https://")):
                continue
            title = link.get_text(" ", strip=True)
            snippet = ""
            snippet_cell = link.find_next("td", class_="result-snippet")
            if snippet_cell is not None:
                snippet = " ".join(snippet_cell.get_text(" ", strip=True).split())
            results.append(
                SearchResult(
                    title=title,
                    url=url,
                    snippet=snippet[:SNIPPET_LIMIT],
                )
            )
            if len(results) >= limit:
                break
        return results


_BACKENDS: dict[str, type[DuckDuckGoLiteBackend]] = {
    "default": DuckDuckGoLiteBackend,
    "duckduckgo-lite": DuckDuckGoLiteBackend,
}


def create_search_backend(name: str = "default") -> SearchBackend:
    """Create a search backend by configured name."""
    key = name.strip().lower()
    backend_cls = _BACKENDS.get(key)
    if backend_cls is None:
        available = ", ".join(sorted(_BACKENDS))
        raise ValueError(f"Unknown search backend {name!r}. Available: {available}")
    return backend_cls()
