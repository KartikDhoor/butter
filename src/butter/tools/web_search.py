"""Web search tool (`web_search`). Implements Part 2 T7 and Session 4.2."""

from __future__ import annotations

from typing import Any

from butter.core import Risk, ToolResult
from butter.search_backend import (
    DEFAULT_MAX_RESULTS,
    MAX_RESULTS_LIMIT,
    SNIPPET_LIMIT,
    SearchBackend,
    SearchBackendError,
    create_search_backend,
)
from butter.tools.base import Tool


class WebSearchTool(Tool):
    """Search the web through the configured backend behind a permission prompt."""

    name = "web_search"
    description = (
        "Search the web and return titles, URLs, and snippets. "
        "Use only when the answer needs current or external information."
    )
    description_short = "Search the web for current or external information."
    risk = Risk.NETWORK
    max_output_chars = 6000
    parameters = {
        "type": "object",
        "properties": {
            "query": {
                "type": "string",
                "description": "Exact search query sent to the configured backend.",
            },
            "max_results": {
                "type": "integer",
                "default": DEFAULT_MAX_RESULTS,
                "minimum": 1,
                "maximum": MAX_RESULTS_LIMIT,
                "description": "Maximum number of results to return (default 5, max 8).",
            },
        },
        "required": ["query"],
    }

    def __init__(
        self,
        search_backend: str = "",
        tavily_api_key: str = "",
        exa_api_key: str = "",
        backend: SearchBackend | None = None,
    ) -> None:
        super().__init__()
        self.search_backend = search_backend.strip().lower()
        self._tavily_api_key = tavily_api_key
        self._exa_api_key = exa_api_key
        self._backend = backend

    @property
    def secrets(self) -> tuple[str, ...]:
        """Return configured search API keys so CLI masking can redact them."""
        return tuple(
            key for key in (self._tavily_api_key, self._exa_api_key) if isinstance(key, str) and key
        )

    def preview(self, args: dict[str, Any]) -> str:
        """Show the exact query and backend name at the permission prompt."""
        query = str(args.get("query", ""))
        backend_label = self.search_backend or "none (not configured)"
        return f"web_search:\n  backend: {backend_label}\n  query: {query}"

    def execute(self, args: dict[str, Any], context: Any = None) -> ToolResult:
        """Run the configured search backend and return a numbered result list."""
        query = str(args.get("query", ""))
        clean_query = query.strip()
        if not clean_query:
            return ToolResult(ok=False, output="Search query must not be empty.")

        limit = max(1, min(int(args.get("max_results", DEFAULT_MAX_RESULTS)), MAX_RESULTS_LIMIT))

        try:
            backend = self._backend or create_search_backend(
                self.search_backend,
                tavily_api_key=self._tavily_api_key,
                exa_api_key=self._exa_api_key,
            )
        except (SearchBackendError, ValueError) as exc:
            return ToolResult(ok=False, output=f"web_search is not ready: {exc}")

        try:
            results = backend.search(clean_query, max_results=limit)
        except (SearchBackendError, ValueError) as exc:
            return ToolResult(
                ok=False,
                output=(
                    f"web_search failed: {exc} "
                    "Configure another backend under [web] search_backend or try again."
                ),
            )

        if not results:
            return ToolResult(ok=True, output=f"No search results found for query: {clean_query}")

        lines: list[str] = []
        for index, result in enumerate(results[:limit], start=1):
            title = result.title.strip() or "(untitled)"
            snippet = " ".join(result.snippet.split())[:SNIPPET_LIMIT]
            lines.append(f"{index}. {title}\n   {result.url}\n   {snippet}")
        return ToolResult(ok=True, output="\n".join(lines))
