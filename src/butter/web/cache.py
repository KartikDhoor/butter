"""24-hour SQLite search result cache (Block 13G, Step 57)."""

from __future__ import annotations

import json
import sqlite3
import time
from pathlib import Path

from butter.search_backend import SearchResult


class SearchCache:
    """Persistent 24-hour SQLite cache for web search results."""

    def __init__(self, db_path: Path, *, ttl_seconds: float = 86400.0) -> None:
        self.db_path = db_path
        self.ttl_seconds = ttl_seconds
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        with self._connect() as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS search_cache (
                    cache_key TEXT PRIMARY KEY,
                    results_json TEXT NOT NULL,
                    created_at REAL NOT NULL
                )
                """
            )

    def _connect(self) -> sqlite3.Connection:
        return sqlite3.connect(str(self.db_path), timeout=5.0)

    @staticmethod
    def _key(query: str, max_results: int) -> str:
        return f"{max_results}:{' '.join(query.strip().lower().split())}"

    def get(self, query: str, max_results: int) -> list[SearchResult] | None:
        """Return cached results if present and within TTL, else None."""
        key = self._key(query, max_results)
        now = time.time()
        with self._connect() as conn:
            row = conn.execute(
                "SELECT results_json, created_at FROM search_cache WHERE cache_key = ?",
                (key,),
            ).fetchone()
            if row is None:
                return None
            raw_json, created_at = row
            if (now - float(created_at)) > self.ttl_seconds:
                conn.execute("DELETE FROM search_cache WHERE cache_key = ?", (key,))
                return None
        try:
            items = json.loads(raw_json)
            return [
                SearchResult(
                    title=str(it.get("title", "")),
                    url=str(it.get("url", "")),
                    snippet=str(it.get("snippet", "")),
                )
                for it in items
                if isinstance(it, dict) and it.get("url")
            ]
        except (json.JSONDecodeError, TypeError):
            return None

    def put(self, query: str, max_results: int, results: list[SearchResult]) -> None:
        """Store search results in the cache."""
        key = self._key(query, max_results)
        payload = json.dumps(
            [{"title": r.title, "url": r.url, "snippet": r.snippet} for r in results],
            ensure_ascii=False,
        )
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO search_cache (cache_key, results_json, created_at)
                VALUES (?, ?, ?)
                ON CONFLICT(cache_key) DO UPDATE SET
                    results_json = excluded.results_json,
                    created_at = excluded.created_at
                """,
                (key, payload, time.time()),
            )
