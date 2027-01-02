"""Pluggable search backend interface and backends (Sessions 4.1 and 4.2).

Implements Part 2 T7 (web_search backend isolation) and Part 3 Section 24.3.
The current backend decision is recorded in
docs/adr/ADR-13-search-backends.md.
"""

from __future__ import annotations

import html
import importlib
import time
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any, Protocol
from urllib.parse import parse_qs, urlparse

import httpx

DEFAULT_MAX_RESULTS = 5
MAX_RESULTS_LIMIT = 8
SNIPPET_LIMIT = 200
DDG_LITE_URL = "https://lite.duckduckgo.com/lite/"
TAVILY_URL = "https://api.tavily.com/search"
EXA_URL = "https://api.exa.ai/search"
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


def _clamp_limit(max_results: int) -> int:
    """Clamp requested result count to the supported 1..8 range."""
    return max(1, min(max_results, MAX_RESULTS_LIMIT))


def _clean_snippet(text: Any) -> str:
    """Normalize whitespace and cap a snippet at 200 characters."""
    if not isinstance(text, str):
        return ""
    return " ".join(text.split())[:SNIPPET_LIMIT]


def _post_json(
    client: httpx.Client | None,
    *,
    backend_name: str,
    url: str,
    payload: dict[str, Any],
    headers: dict[str, str],
    timeout: float,
) -> httpx.Response:
    """POST JSON to a search backend and turn network failures into clear errors."""
    try:
        if client is None:
            with httpx.Client(timeout=timeout, follow_redirects=True) as active:
                return active.post(url, json=payload, headers=headers)
        return client.post(url, json=payload, headers=headers)
    except httpx.TimeoutException as exc:
        raise SearchBackendError(
            f"{backend_name} search request timed out. Check your network and try again."
        ) from exc
    except httpx.HTTPError as exc:
        raise SearchBackendError(
            f"{backend_name} search request failed ({type(exc).__name__})."
        ) from exc


def _raise_for_status(
    response: httpx.Response,
    *,
    backend_name: str,
    env_var: str,
    config_key: str,
) -> None:
    """Map HTTP status codes to clear search backend errors."""
    status = response.status_code
    if status == 200:
        return
    if status in (401, 403):
        raise SearchBackendError(
            f"{backend_name} rejected the API key (HTTP {status}). "
            f"Check {env_var} or {config_key} under [web] in ~/.butter/config.toml."
        )
    if status == 402:
        raise SearchBackendError(
            f"{backend_name} account is out of credits (HTTP 402). Check your account balance."
        )
    if status == 429:
        retry_after = response.headers.get("Retry-After")
        hint = f" Retry after {retry_after} seconds." if retry_after else ""
        raise SearchBackendError(
            f"{backend_name} rate limit exceeded (HTTP 429).{hint} Try again later."
        )
    if status == 432:
        raise SearchBackendError(
            f"Tavily plan usage limit reached (HTTP {status}). "
            "Check your plan usage or upgrade."
        )
    if status == 433:
        raise SearchBackendError(
            f"Tavily pay-as-you-go limit reached (HTTP {status}). "
            "Check your account billing or upgrade."
        )
    if 500 <= status <= 599:
        raise SearchBackendError(
            f"{backend_name} server error (HTTP {status}). Try again later."
        )
    raise SearchBackendError(
        f"{backend_name} rejected the request (HTTP {status})."
    )


def _decode_json(response: httpx.Response, backend_name: str) -> dict[str, Any]:
    """Parse a JSON object response or raise a clear malformed-JSON error."""
    try:
        data = response.json()
    except ValueError as exc:
        raise SearchBackendError(
            f"{backend_name} returned malformed JSON."
        ) from exc
    if not isinstance(data, dict):
        raise SearchBackendError(f"{backend_name} returned malformed JSON (expected an object).")
    results = data.get("results")
    if not isinstance(results, list):
        raise SearchBackendError(
            f"{backend_name} returned malformed JSON (missing results list)."
        )
    return data


class DuckDuckGoLiteBackend:
    """Unreliable no-key backend that parses DuckDuckGo Lite HTML results."""

    name = "duckduckgo-lite"

    def __init__(self, client: httpx.Client | None = None, timeout: float = 15.0) -> None:
        self._client = client
        self._timeout = timeout

    def search(self, query: str, max_results: int = DEFAULT_MAX_RESULTS) -> list[SearchResult]:
        """Fetch and parse DuckDuckGo Lite results for query."""
        clean_query = query.strip()
        if not clean_query:
            raise ValueError("search query must not be empty")
        limit = _clamp_limit(max_results)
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
        from bs4 import BeautifulSoup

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


class TavilyBackend:
    """Keyed search backend using the Tavily Search API."""

    name = "tavily"
    env_var = "BUTTER_TAVILY_API_KEY"
    config_key = "tavily_api_key"

    def __init__(
        self,
        api_key: str,
        client: httpx.Client | None = None,
        timeout: float = 20.0,
    ) -> None:
        key = api_key.strip()
        if not key:
            raise SearchBackendError(
                "Tavily search backend requires an API key. Set BUTTER_TAVILY_API_KEY "
                "or add tavily_api_key under [web] in ~/.butter/config.toml."
            )
        self._api_key = key
        self._client = client
        self._timeout = timeout

    def search(self, query: str, max_results: int = DEFAULT_MAX_RESULTS) -> list[SearchResult]:
        """Search Tavily and map results[].title/url/content to SearchResult."""
        clean_query = query.strip()
        if not clean_query:
            raise ValueError("search query must not be empty")
        limit = _clamp_limit(max_results)
        payload = {"query": clean_query, "max_results": limit}
        headers = {
            "Authorization": f"Bearer {self._api_key}",
            "Content-Type": "application/json",
        }
        response = _post_json(
            self._client,
            backend_name="Tavily",
            url=TAVILY_URL,
            payload=payload,
            headers=headers,
            timeout=self._timeout,
        )
        _raise_for_status(
            response,
            backend_name="Tavily",
            env_var=self.env_var,
            config_key=self.config_key,
        )
        data = _decode_json(response, "Tavily")
        results: list[SearchResult] = []
        for item in data["results"][:limit]:
            if not isinstance(item, dict):
                continue
            url = item.get("url")
            if not isinstance(url, str):
                continue
            title = item.get("title")
            results.append(
                SearchResult(
                    title=title if isinstance(title, str) else "",
                    url=url,
                    snippet=_clean_snippet(item.get("content")),
                )
            )
        return results


class ExaBackend:
    """Keyed search backend using the Exa Search API."""

    name = "exa"
    env_var = "BUTTER_EXA_API_KEY"
    config_key = "exa_api_key"

    def __init__(
        self,
        api_key: str,
        client: httpx.Client | None = None,
        timeout: float = 20.0,
    ) -> None:
        key = api_key.strip()
        if not key:
            raise SearchBackendError(
                "Exa search backend requires an API key. Set BUTTER_EXA_API_KEY "
                "or add exa_api_key under [web] in ~/.butter/config.toml."
            )
        self._api_key = key
        self._client = client
        self._timeout = timeout

    def search(self, query: str, max_results: int = DEFAULT_MAX_RESULTS) -> list[SearchResult]:
        """Search Exa and map results[].title/url/highlights (or text) to SearchResult."""
        clean_query = query.strip()
        if not clean_query:
            raise ValueError("search query must not be empty")
        limit = _clamp_limit(max_results)
        payload: dict[str, Any] = {
            "query": clean_query,
            "numResults": limit,
            "type": "lite",
            "contents": {"highlights": True},
        }
        headers = {
            "x-api-key": self._api_key,
            "Content-Type": "application/json",
        }
        response = _post_json(
            self._client,
            backend_name="Exa",
            url=EXA_URL,
            payload=payload,
            headers=headers,
            timeout=self._timeout,
        )
        _raise_for_status(
            response,
            backend_name="Exa",
            env_var=self.env_var,
            config_key=self.config_key,
        )
        data = _decode_json(response, "Exa")
        results: list[SearchResult] = []
        for item in data["results"][:limit]:
            if not isinstance(item, dict):
                continue
            url = item.get("url")
            if not isinstance(url, str):
                continue
            title = item.get("title")
            highlights = item.get("highlights")
            snippet_text: Any = item.get("text")
            if isinstance(highlights, list) and highlights:
                snippet_text = " ".join(h for h in highlights if isinstance(h, str))
            results.append(
                SearchResult(
                    title=title if isinstance(title, str) else "",
                    url=url,
                    snippet=_clean_snippet(snippet_text),
                )
            )
        return results


class DdgsBackend:
    """Zero-server DuckDuckGo search via the optional ``ddgs`` package (Block 13G)."""

    name = "ddgs"

    def __init__(self, *, timeout: float = 15.0) -> None:
        self._timeout = timeout

    def search(self, query: str, max_results: int = DEFAULT_MAX_RESULTS) -> list[SearchResult]:
        clean_query = query.strip()
        if not clean_query:
            raise ValueError("search query must not be empty")
        limit = _clamp_limit(max_results)

        ddgs_cls: Any = None
        for mod_name in ("ddgs", "duckduckgo_search"):
            try:
                mod = importlib.import_module(mod_name)
                ddgs_cls = getattr(mod, "DDGS", None)
                if ddgs_cls is not None:
                    break
            except ImportError:
                continue
        if ddgs_cls is None:
            raise SearchBackendError(
                "ddgs search backend is not installed. Run: pip install butter-agent[search]"
            )

        try:
            with ddgs_cls(timeout=self._timeout) as client:
                raw_items = list(client.text(clean_query, max_results=limit))
        except Exception as exc:
            raise SearchBackendError(f"ddgs search failed: {exc}") from exc

        results: list[SearchResult] = []
        for item in raw_items[:limit]:
            if not isinstance(item, dict):
                continue
            url = item.get("href") or item.get("url")
            if not isinstance(url, str) or not url.strip():
                continue
            results.append(
                SearchResult(
                    title=str(item.get("title") or "").strip(),
                    url=url.strip(),
                    snippet=_clean_snippet(item.get("body") or item.get("snippet")),
                )
            )
        return results


class FallbackSearchBackend:
    """Ordered fallback chain with 5-minute circuit breaker, dedupe, and domain blocklist."""

    name = "fallback"

    def __init__(
        self,
        backends: Sequence[SearchBackend],
        *,
        circuit_ttl_s: float = 300.0,
        block_domains: Sequence[str] = (),
    ) -> None:
        self._backends = list(backends)
        self._circuit_ttl_s = circuit_ttl_s
        self._block_domains = tuple(d.strip().lower() for d in block_domains if d.strip())
        self._open_until: dict[str, float] = {}

    def is_circuit_open(self, backend_name: str) -> bool:
        until = self._open_until.get(backend_name, 0.0)
        return time.monotonic() < until

    def search(self, query: str, max_results: int = DEFAULT_MAX_RESULTS) -> list[SearchResult]:
        clean_query = query.strip()
        if not clean_query:
            raise ValueError("search query must not be empty")
        limit = _clamp_limit(max_results)
        errors: list[str] = []

        for backend in self._backends:
            bname = getattr(backend, "name", type(backend).__name__)
            if self.is_circuit_open(bname):
                continue
            try:
                raw = backend.search(clean_query, max_results=limit)
                seen_urls: set[str] = set()
                filtered: list[SearchResult] = []
                for res in raw:
                    host = (urlparse(res.url).hostname or "").lower()
                    if any(host == bd or host.endswith("." + bd) for bd in self._block_domains):
                        continue
                    norm_url = res.url.rstrip("/")
                    if norm_url in seen_urls:
                        continue
                    seen_urls.add(norm_url)
                    filtered.append(res)
                return filtered[:limit]
            except Exception as exc:
                self._open_until[bname] = time.monotonic() + self._circuit_ttl_s
                errors.append(f"{bname}: {exc}")

        raise SearchBackendError(
            "All search backends failed or have open circuits: " + "; ".join(errors)
        )


_BACKENDS: dict[str, type[DuckDuckGoLiteBackend] | type[TavilyBackend] | type[ExaBackend]] = {
    "duckduckgo-lite": DuckDuckGoLiteBackend,
    "tavily": TavilyBackend,
    "exa": ExaBackend,
}


def create_search_backend(
    name: str | None = None,
    *,
    tavily_api_key: str = "",
    exa_api_key: str = "",
    client: httpx.Client | None = None,
) -> SearchBackend:
    """Create a configured search backend by name (no default backend)."""
    if name is None or not name.strip():
        raise SearchBackendError(
            "web_search has no search backend configured. Add search_backend under [web] "
            "in ~/.butter/config.toml (use 'tavily' or 'exa'), set its API key with "
            "BUTTER_TAVILY_API_KEY or BUTTER_EXA_API_KEY (or tavily_api_key / "
            "exa_api_key under [web]), or remove the tool."
        )
    key = name.strip().lower()
    if "," in key:
        chain: list[SearchBackend] = []
        for part in key.split(","):
            p = part.strip()
            if not p:
                continue
            try:
                chain.append(
                    create_search_backend(
                        p,
                        tavily_api_key=tavily_api_key,
                        exa_api_key=exa_api_key,
                        client=client,
                    )
                )
            except SearchBackendError:
                continue
        if not chain:
            raise SearchBackendError(f"No usable backends in search chain '{name}'.")
        return FallbackSearchBackend(chain)
    if key == "ddgs":
        return DdgsBackend()
    if key == "searxng":
        from butter.web.searxng import SearxngBackend

        return SearxngBackend()
    if key == "tavily":
        return TavilyBackend(tavily_api_key, client=client)
    if key == "exa":
        return ExaBackend(exa_api_key, client=client)
    if key == "duckduckgo-lite":
        return DuckDuckGoLiteBackend(client=client)
    available = ", ".join(sorted(_BACKENDS))
    raise ValueError(f"Unknown search backend {name!r}. Available: {available}")
