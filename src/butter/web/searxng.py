"""Scoped SearXNG search backend (Session 8.20, Section 11A.3)."""

from __future__ import annotations

import html
import ipaddress
import re
import time
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlsplit, urlunsplit

import httpx

from butter.search_backend import SearchBackendError, SearchResult
from butter.session.audit import mask_secrets

DEFAULT_SEARXNG_URL = "http://127.0.0.1:8888"
MAX_QUERY_CHARS = 200
MAX_RESPONSE_BYTES = 1024 * 1024  # 1 MB hard cap
DEFAULT_CONNECT_TIMEOUT = 5.0
DEFAULT_TOTAL_TIMEOUT = 20.0
DEFAULT_SNIPPET_CHARS = 240
DEFAULT_MAX_RESULTS = 5

_HTML_TAG_RE = re.compile(r"<[^>]+>")
_SENSITIVE_QUERY_RE = re.compile(
    r"(?:\.env\b|id_rsa\b|id_ed25519\b|\.butter[/\\]config|credentials\.json\b|\.pem\b)",
    re.IGNORECASE,
)


class SearxngError(SearchBackendError):
    """Typed SearXNG search error mapped to Section 11A.7 failure classes."""

    def __init__(self, error_class: str, message: str) -> None:
        super().__init__(message)
        self.error_class = error_class


def _is_loopback_host(host: str) -> bool:
    clean = host.strip().lower().strip("[]")
    if clean in ("localhost", "127.0.0.1", "::1"):
        return True
    try:
        return ipaddress.ip_address(clean).is_loopback
    except ValueError:
        return False


def _is_private_or_link_local(host: str) -> bool:
    clean = host.strip().lower().strip("[]")
    if _is_loopback_host(clean):
        return False
    try:
        addr = ipaddress.ip_address(clean)
        return addr.is_private or addr.is_link_local or addr.is_reserved
    except ValueError:
        return clean.endswith(".local")


def validate_searxng_url(
    url: str, *, allow_private: bool = False
) -> tuple[str, str | None]:
    """Validate the configured SearXNG base URL.

    Loopback hosts are allowed without `allow_private`. Non-loopback private or
    link-local hosts require `allow_private=True` and emit a warning.
    """
    raw = (url or "").strip().rstrip("/")
    parsed = urlsplit(raw)
    scheme = parsed.scheme.lower()
    if scheme not in ("http", "https"):
        raise SearxngError(
            "WEB_BACKEND_DOWN",
            "SearXNG URL must use http or https.",
        )
    host = parsed.hostname or ""
    if not host:
        raise SearxngError("WEB_BACKEND_DOWN", "SearXNG URL is missing a host.")

    warning: str | None = None
    if _is_loopback_host(host):
        return raw, None
    if _is_private_or_link_local(host):
        if not allow_private:
            raise SearxngError(
                "WEB_BACKEND_DOWN",
                f"Non-loopback private SearXNG host '{host}' requires "
                "web.searxng.allow_private = true.",
            )
        warning = f"Using non-loopback private SearXNG URL '{raw}'."
    elif scheme == "http":
        if not allow_private:
            raise SearxngError(
                "WEB_BACKEND_DOWN",
                f"Non-loopback plain http SearXNG URL '{raw}' requires "
                "https or allow_private = true.",
            )
        warning = f"Using plain http for non-loopback SearXNG URL '{raw}'."
    return raw, warning


def validate_search_query(
    query: str, *, extra_secrets: Sequence[str] = ()
) -> str:
    """Enforce single-line, <= 200 char, secret-free search query hygiene."""
    raw = (query or "").strip()
    if not raw:
        raise SearxngError("WEB_EMPTY", "Search query must not be empty.")
    if "\n" in raw or "\r" in raw:
        raise SearxngError(
            "WEB_QUERY_BLOCKED",
            "Search query must be a single line (no newlines).",
        )
    if len(raw) > MAX_QUERY_CHARS:
        raise SearxngError(
            "WEB_QUERY_BLOCKED",
            f"Search query exceeds {MAX_QUERY_CHARS} characters ({len(raw)}).",
        )
    if _SENSITIVE_QUERY_RE.search(raw):
        raise SearxngError(
            "WEB_QUERY_BLOCKED",
            "Search query blocked: references a sensitive file pattern.",
        )
    if mask_secrets(raw, tuple(extra_secrets)) != raw:
        raise SearxngError(
            "WEB_QUERY_BLOCKED",
            "Search query blocked: matches a secret or API key pattern.",
        )
    return raw


def _normalize_url(raw: str) -> str:
    parsed = urlsplit(raw.strip())
    if parsed.scheme.lower() not in ("http", "https") or not parsed.netloc:
        return ""
    path = parsed.path.rstrip("/") or "/"
    return urlunsplit(
        (parsed.scheme.lower(), parsed.netloc.lower(), path, parsed.query, "")
    )


def _strip_html_snippet(raw: Any, limit: int) -> str:
    if not isinstance(raw, str):
        return ""
    text = html.unescape(_HTML_TAG_RE.sub(" ", raw))
    normalized = " ".join(text.split())
    if len(normalized) <= limit:
        return normalized
    return normalized[: max(1, limit - 3)].rstrip() + "..."


@dataclass(frozen=True)
class SearxngHit(SearchResult):
    """SearchResult extended with the upstream SearXNG engine name."""

    engine: str = ""


class SearxngBackend:
    """Scoped SearXNG JSON search client (never shares exemption with fetch_url)."""

    name = "searxng"

    def __init__(
        self,
        base_url: str = DEFAULT_SEARXNG_URL,
        *,
        allow_private: bool = False,
        blocked_domains: Sequence[str] = (),
        snippet_chars: int = DEFAULT_SNIPPET_CHARS,
        max_results: int = DEFAULT_MAX_RESULTS,
        categories: str = "general",
        language: str = "auto",
        extra_secrets: Sequence[str] = (),
        transport: httpx.BaseTransport | None = None,
        sleep_fn: Any = time.sleep,
    ) -> None:
        clean_url, warning = validate_searxng_url(
            base_url, allow_private=allow_private
        )
        self.base_url = clean_url
        self.warning = warning
        self.allow_private = allow_private
        self.blocked_domains = tuple(d.strip().lower() for d in blocked_domains if d.strip())
        self.snippet_chars = max(40, int(snippet_chars))
        self.max_results = max(1, min(8, int(max_results)))
        self.categories = categories
        self.language = language
        self.extra_secrets = tuple(extra_secrets)
        self._transport = transport
        self._sleep = sleep_fn

    def _client(self) -> httpx.Client:
        timeout = httpx.Timeout(
            DEFAULT_TOTAL_TIMEOUT, connect=DEFAULT_CONNECT_TIMEOUT
        )
        kwargs: dict[str, Any] = {
            "timeout": timeout,
            "follow_redirects": False,
        }
        if self._transport is not None:
            kwargs["transport"] = self._transport
        return httpx.Client(**kwargs)

    def search(
        self, query: str, max_results: int = DEFAULT_MAX_RESULTS
    ) -> list[SearchResult]:
        """Query SearXNG `/search?format=json` and return normalized hits."""
        clean_query = validate_search_query(query, extra_secrets=self.extra_secrets)
        limit = max(1, min(self.max_results, int(max_results)))
        params = {
            "q": clean_query,
            "format": "json",
            "categories": self.categories,
            "language": self.language,
        }
        endpoint = f"{self.base_url}/search"

        data: dict[str, Any] | None = None
        for attempt in range(2):
            try:
                with self._client() as client:
                    with client.stream("GET", endpoint, params=params) as resp:
                        if resp.status_code == 403:
                            raise SearxngError(
                                "WEB_JSON_DISABLED",
                                "SearXNG returned HTTP 403: enable `json` under "
                                "`search.formats` in settings.yml.",
                            )
                        if resp.status_code == 429:
                            if attempt == 0:
                                self._sleep(1.0)
                                continue
                            raise SearxngError(
                                "WEB_RATE_LIMITED",
                                "SearXNG returned HTTP 429 (rate limited); wait or use fallback.",
                            )
                        if resp.is_redirect or 300 <= resp.status_code < 400:
                            raise SearxngError(
                                "WEB_BACKEND_DOWN",
                                "SearXNG attempted a redirect, which is refused.",
                            )
                        resp.raise_for_status()
                        buf = bytearray()
                        for chunk in resp.iter_bytes():
                            buf.extend(chunk)
                            if len(buf) > MAX_RESPONSE_BYTES:
                                raise SearxngError(
                                    "WEB_TOO_BIG",
                                    f"SearXNG response exceeded {MAX_RESPONSE_BYTES} bytes.",
                                )
                        data = resp._json if hasattr(resp, "_json") else None
                        if data is None:
                            import json

                            data = json.loads(bytes(buf).decode("utf-8", errors="replace"))
                        break
            except SearxngError:
                raise
            except httpx.ConnectError as exc:
                raise SearxngError(
                    "WEB_BACKEND_DOWN",
                    f"SearXNG is unreachable at {self.base_url} ({exc}). "
                    "Start the SearXNG container or run `butter search setup`.",
                ) from exc
            except httpx.TimeoutException as exc:
                raise SearxngError(
                    "WEB_BACKEND_DOWN",
                    f"SearXNG timed out at {self.base_url}: {exc}",
                ) from exc
            except (httpx.HTTPError, ValueError) as exc:
                raise SearxngError(
                    "WEB_BACKEND_DOWN",
                    f"SearXNG request failed: {exc}",
                ) from exc

        if not isinstance(data, dict):
            raise SearxngError("WEB_BACKEND_DOWN", "SearXNG returned non-JSON data.")

        raw_results = data.get("results") or []
        hits: list[SearchResult] = []
        seen_urls: set[str] = set()
        for item in raw_results:
            if not isinstance(item, dict):
                continue
            norm = _normalize_url(str(item.get("url") or ""))
            if not norm or norm in seen_urls:
                continue
            host = (urlsplit(norm).hostname or "").lower()
            if any(host == d or host.endswith(f".{d}") for d in self.blocked_domains):
                continue
            seen_urls.add(norm)
            title = " ".join(str(item.get("title") or norm).split())[:160]
            snippet = _strip_html_snippet(
                item.get("content") or item.get("snippet") or "",
                self.snippet_chars,
            )
            engine = str(item.get("engine") or "searxng").strip()
            hits.append(SearxngHit(title=title, url=norm, snippet=snippet, engine=engine))
            if len(hits) >= limit:
                break

        if not hits:
            raise SearxngError(
                "WEB_EMPTY",
                "SearXNG returned 0 usable results; try one shorter, less quoted query.",
            )
        return hits
