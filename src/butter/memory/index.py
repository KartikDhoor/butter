"""Derived SQLite FTS5 search index over `.butter/memory/` (Session 7.2)."""

from __future__ import annotations

import hashlib
import logging
import re
import sqlite3
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path

from butter.memory.store import (
    _FACT_FILE_RE,
    Fact,
    MarkdownMemoryStore,
    parse_fact_text,
)

logger = logging.getLogger(__name__)

INDEX_DB_RELATIVE = Path(".butter") / "index.db"
_TOKEN_RE = re.compile(r"[a-z0-9]+")
_STOP_WORDS = frozenset(
    {
        "a",
        "an",
        "and",
        "are",
        "as",
        "at",
        "be",
        "by",
        "for",
        "from",
        "how",
        "i",
        "in",
        "is",
        "it",
        "my",
        "of",
        "on",
        "or",
        "that",
        "the",
        "this",
        "to",
        "what",
        "when",
        "where",
        "which",
        "who",
        "with",
    }
)


@dataclass(frozen=True)
class ReindexStats:
    """Summary of one `MemoryIndex.reindex()` pass."""

    total: int
    indexed: int
    removed: int
    unchanged: int
    rebuilt: bool = False


@dataclass(frozen=True)
class MemorySearchResult:
    """One ranked FTS5 search match."""

    id: int
    text: str
    tags: tuple[str, ...]
    score: float
    created: str
    updated: str
    hits: int
    last_used: str


def build_fts_query(query: str) -> str:
    """Build an escaped FTS5 prefix OR query, dropping common stop words."""
    raw_tokens = _TOKEN_RE.findall(query.lower())
    if not raw_tokens:
        return ""
    filtered = [tok for tok in raw_tokens if tok not in _STOP_WORDS]
    tokens = filtered if filtered else raw_tokens
    seen: set[str] = set()
    parts: list[str] = []
    for tok in tokens:
        if tok not in seen:
            seen.add(tok)
            parts.append(f'"{tok}"*')
    return " OR ".join(parts)


def _file_sha256(path: Path) -> str:
    """Return hex SHA-256 digest of a file's bytes."""
    return hashlib.sha256(path.read_bytes()).hexdigest()


class MemoryIndex:
    """Rebuildable SQLite FTS5 cache at `<workspace>/.butter/index.db`."""

    def __init__(self, store: MarkdownMemoryStore) -> None:
        self.store = store
        self.db_path = store.workspace_root / INDEX_DB_RELATIVE
        self.notices: list[str] = []

    def _connect(self) -> sqlite3.Connection:
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(str(self.db_path))
        try:
            conn.execute(
                "CREATE VIRTUAL TABLE IF NOT EXISTS facts_fts "
                "USING fts5(id UNINDEXED, tags, body)"
            )
            conn.execute(
                "CREATE TABLE IF NOT EXISTS files("
                "path TEXT PRIMARY KEY, id INTEGER, hash TEXT, mtime REAL)"
            )
        except BaseException:
            conn.close()
            raise
        return conn

    def _recover_corrupt_db(self, exc: Exception) -> None:
        """Move corrupt index.db aside to index.db.bad and record one notice."""
        bad_path = self.db_path.with_name(self.db_path.name + ".bad")
        try:
            if bad_path.exists():
                bad_path.unlink()
            if self.db_path.exists():
                self.db_path.replace(bad_path)
        except OSError:
            self.db_path.unlink(missing_ok=True)
        notice = (
            f"Rebuilt corrupt memory index ({exc}); moved bad DB to {bad_path.name}."
        )
        self.notices.append(notice)
        logger.warning(notice)

    def _sync(self, conn: sqlite3.Connection) -> ReindexStats:
        """Synchronize `files` and `facts_fts` incrementally by SHA-256 hash."""
        existing_rows: dict[str, tuple[int, str]] = {
            row[0]: (int(row[1]), str(row[2]))
            for row in conn.execute("SELECT path, id, hash FROM files").fetchall()
        }

        current_entries: dict[str, tuple[bytes, str, float, Path]] = {}
        if self.store.memory_dir.is_dir():
            for entry in sorted(self.store.memory_dir.iterdir(), key=lambda p: p.name):
                if entry.name.startswith(".") or entry.is_dir():
                    continue
                if entry.suffix.lower() != ".md" or not _FACT_FILE_RE.match(entry.name):
                    continue
                rel = entry.relative_to(self.store.workspace_root).as_posix()
                raw_bytes = entry.read_bytes()
                digest = hashlib.sha256(raw_bytes).hexdigest()
                mtime = float(entry.stat().st_mtime)
                current_entries[rel] = (raw_bytes, digest, mtime, entry)

        removed_rels = [rel for rel in existing_rows if rel not in current_entries]
        to_upsert: list[tuple[str, Fact, str, float]] = []
        for rel, (raw_bytes, digest, mtime, entry) in current_entries.items():
            prev = existing_rows.get(rel)
            if prev is not None and prev[1] == digest:
                continue
            fact = parse_fact_text(raw_bytes.decode("utf-8-sig", errors="replace"), path=entry)
            if fact is None:
                continue
            to_upsert.append((rel, fact, digest, mtime))

        with conn:
            if removed_rels:
                conn.executemany(
                    "DELETE FROM facts_fts WHERE id = ?",
                    [(existing_rows[rel][0],) for rel in removed_rels],
                )
                conn.executemany(
                    "DELETE FROM files WHERE path = ?",
                    [(rel,) for rel in removed_rels],
                )

            if to_upsert:
                existing_ids_to_replace = [
                    (fact.id,)
                    for rel, fact, _d, _m in to_upsert
                    if rel in existing_rows
                ]
                if existing_ids_to_replace:
                    conn.executemany(
                        "DELETE FROM facts_fts WHERE id = ?",
                        existing_ids_to_replace,
                    )
                conn.executemany(
                    "INSERT INTO facts_fts(id, tags, body) VALUES (?, ?, ?)",
                    [
                        (fact.id, " ".join(fact.tags), fact.text)
                        for _rel, fact, _d, _m in to_upsert
                    ],
                )
                conn.executemany(
                    "INSERT OR REPLACE INTO files(path, id, hash, mtime) "
                    "VALUES (?, ?, ?, ?)",
                    [
                        (rel, fact.id, digest, mtime)
                        for rel, fact, digest, mtime in to_upsert
                    ],
                )

        total = len(current_entries)
        indexed = len(to_upsert)
        return ReindexStats(
            total=total,
            indexed=indexed,
            removed=len(removed_rels),
            unchanged=total - indexed,
        )

    def reindex(self, *, rebuild: bool = False) -> ReindexStats:
        """Incrementally sync index.db with disk files, or rebuild from scratch."""
        if rebuild:
            self.db_path.unlink(missing_ok=True)
        try:
            with closing(self._connect()) as conn:
                stats = self._sync(conn)
            return ReindexStats(
                total=stats.total,
                indexed=stats.indexed,
                removed=stats.removed,
                unchanged=stats.unchanged,
                rebuilt=rebuild,
            )
        except sqlite3.DatabaseError as exc:
            self._recover_corrupt_db(exc)
            with closing(self._connect()) as conn:
                stats = self._sync(conn)
            return ReindexStats(
                total=stats.total,
                indexed=stats.indexed,
                removed=stats.removed,
                unchanged=stats.unchanged,
                rebuilt=True,
            )

    def search(self, query: str, limit: int = 5) -> list[MemorySearchResult]:
        """Search indexed facts lazily (auto-reindexing disk changes first)."""
        fts_query = build_fts_query(query)
        if not fts_query or limit < 1:
            return []

        self.reindex()
        facts_by_id = {fact.id: fact for fact in self.store.list()}
        if not facts_by_id:
            return []

        def _run_query() -> list[tuple[int, float]]:
            with closing(self._connect()) as conn:
                rows = conn.execute(
                    "SELECT id, bm25(facts_fts, 2.0, 1.0) AS rank "
                    "FROM facts_fts WHERE facts_fts MATCH ? "
                    "ORDER BY rank ASC LIMIT ?",
                    (fts_query, limit),
                ).fetchall()
            return [(int(row[0]), float(row[1])) for row in rows]

        try:
            matched = _run_query()
        except sqlite3.DatabaseError as exc:
            self._recover_corrupt_db(exc)
            self.reindex()
            matched = _run_query()

        results: list[MemorySearchResult] = []
        for fact_id, raw_rank in matched:
            fact = facts_by_id.get(fact_id)
            if fact is None:
                continue
            results.append(
                MemorySearchResult(
                    id=fact.id,
                    text=fact.text,
                    tags=fact.tags,
                    score=-raw_rank,
                    created=fact.created,
                    updated=fact.updated,
                    hits=fact.hits,
                    last_used=fact.last_used,
                )
            )
        return results
