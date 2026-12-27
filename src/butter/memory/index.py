"""Derived SQLite FTS5 search index over `.butter/memory/` (Session 7.2)."""

from __future__ import annotations

import hashlib
import logging
import os
import re
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path

from butter.health.ledger import FailureLedger
from butter.memory.store import (
    _FACT_FILE_RE,
    Fact,
    MarkdownMemoryStore,
    parse_fact_file,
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


def relevance_from_bm25(raw_rank: float) -> float:
    """Flip an FTS5 bm25 rank (negative is better) to a positive relevance score."""
    return max(0.0, -float(raw_rank))


def build_fts_query(query: str) -> str:
    """Build an escaped FTS5 prefix OR query, dropping common stop words."""
    raw_tokens = _TOKEN_RE.findall(query.lower())
    if not raw_tokens:
        return ""
    filtered = [tok for tok in raw_tokens if tok not in _STOP_WORDS]
    if not filtered:
        return ""
    seen: set[str] = set()
    parts: list[str] = []
    for tok in filtered:
        if tok not in seen:
            seen.add(tok)
            parts.append(f'"{tok}"*')
    return " OR ".join(parts)


class MemoryIndex:
    """Rebuildable SQLite FTS5 cache at `<workspace>/.butter/index.db`."""

    def __init__(self, store: MarkdownMemoryStore) -> None:
        self.store = store
        self.db_path = store.workspace_root / INDEX_DB_RELATIVE
        self.notices: list[str] = []
        self._schema_ready = False

    def _connect(self) -> sqlite3.Connection:
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        if not self.db_path.is_file():
            self._schema_ready = False
        conn = sqlite3.connect(str(self.db_path))
        if not self._schema_ready:
            try:
                conn.execute(
                    "CREATE VIRTUAL TABLE IF NOT EXISTS facts_fts "
                    "USING fts5(id UNINDEXED, tags, body)"
                )
                conn.execute(
                    "CREATE TABLE IF NOT EXISTS files("
                    "path TEXT PRIMARY KEY, id INTEGER, hash TEXT, mtime REAL, "
                    "size INTEGER DEFAULT -1)"
                )
                cols = {
                    row[1]
                    for row in conn.execute("PRAGMA table_info(files)").fetchall()
                }
                if "size" not in cols:
                    conn.execute("ALTER TABLE files ADD COLUMN size INTEGER DEFAULT -1")
                self._schema_ready = True
            except BaseException:
                conn.close()
                raise
        return conn

    def _recover_corrupt_db(self, exc: Exception) -> None:
        """Move corrupt index.db aside to index.db.bad and record one notice."""
        self._schema_ready = False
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
        """Synchronize `files` and `facts_fts` using (size, mtime) fast path + SHA-256."""
        existing_rows: dict[str, tuple[int, str, float, int]] = {
            row[0]: (int(row[1]), str(row[2]), float(row[3]), int(row[4]))
            for row in conn.execute(
                "SELECT path, id, hash, mtime, COALESCE(size, -1) FROM files"
            ).fetchall()
        }

        present_rels: set[str] = set()
        to_upsert: list[tuple[str, Fact, str, float, int]] = []
        ws_root_str = str(self.store.workspace_root)
        need_read: list[tuple[str, Path, float, int, tuple[int, str, float, int] | None]] = []

        if self.store.memory_dir.is_dir():
            with os.scandir(self.store.memory_dir) as it:
                entries = sorted(
                    (
                        e
                        for e in it
                        if not e.name.startswith(".")
                        and e.name.lower().endswith(".md")
                        and _FACT_FILE_RE.match(e.name)
                        and e.is_file()
                    ),
                    key=lambda e: e.name,
                )
            for direntry in entries:
                entry_path = Path(direntry.path)
                rel = os.path.relpath(direntry.path, ws_root_str).replace("\\", "/")
                present_rels.add(rel)
                st = direntry.stat()
                mtime = float(st.st_mtime)
                size = int(st.st_size)

                prev = existing_rows.get(rel)
                if prev is not None and prev[3] == size and prev[2] == mtime:
                    continue
                need_read.append((rel, entry_path, mtime, size, prev))

        def _read_and_hash(
            item: tuple[str, Path, float, int, tuple[int, str, float, int] | None],
        ) -> tuple[str, Path, float, int, tuple[int, str, float, int] | None, bytes, str]:
            rel, entry_path, mtime, size, prev = item
            raw_bytes = entry_path.read_bytes()
            digest = hashlib.sha256(raw_bytes).hexdigest()
            return rel, entry_path, mtime, size, prev, raw_bytes, digest

        if len(need_read) >= 16:
            with ThreadPoolExecutor(max_workers=4) as pool:
                read_results = list(pool.map(_read_and_hash, need_read))
        else:
            read_results = [_read_and_hash(item) for item in need_read]

        for rel, entry_path, mtime, size, prev, raw_bytes, digest in read_results:
            if prev is not None and prev[1] == digest:
                to_upsert.append(
                    (
                        rel,
                        Fact(
                            id=prev[0],
                            text="",
                            created="",
                            updated="",
                            source="user",
                            path=entry_path,
                        ),
                        digest,
                        mtime,
                        size,
                    )
                )
                continue
            fact = parse_fact_text(
                raw_bytes.decode("utf-8-sig", errors="replace"), path=entry_path
            )
            if fact is None:
                continue
            to_upsert.append((rel, fact, digest, mtime, size))

        removed_rels = [rel for rel in existing_rows if rel not in present_rels]
        content_upserts = [item for item in to_upsert if item[1].text != ""]
        meta_only_upserts = [item for item in to_upsert if item[1].text == ""]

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

            if content_upserts:
                existing_ids_to_replace = [
                    (fact.id,)
                    for rel, fact, _d, _m, _s in content_upserts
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
                        for _rel, fact, _d, _m, _s in content_upserts
                    ],
                )
                conn.executemany(
                    "INSERT OR REPLACE INTO files(path, id, hash, mtime, size) "
                    "VALUES (?, ?, ?, ?, ?)",
                    [
                        (rel, fact.id, digest, mtime, size)
                        for rel, fact, digest, mtime, size in content_upserts
                    ],
                )

            if meta_only_upserts:
                conn.executemany(
                    "UPDATE files SET mtime = ?, size = ? WHERE path = ?",
                    [
                        (mtime, size, rel)
                        for rel, _fact, _d, mtime, size in meta_only_upserts
                    ],
                )

        total = len(present_rels)
        indexed = len(content_upserts)
        return ReindexStats(
            total=total,
            indexed=indexed,
            removed=len(removed_rels),
            unchanged=total - indexed,
        )

    def reindex(self, *, rebuild: bool = False) -> ReindexStats:
        """Incrementally sync index.db with disk files, or rebuild from scratch."""
        if rebuild:
            self._schema_ready = False
            self.db_path.unlink(missing_ok=True)
        try:
            with closing(self._connect()) as conn:
                stats = self._sync(conn)
                FailureLedger(self.store.workspace_root, db_path=self.db_path).rebuild(
                    conn=conn
                )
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
                FailureLedger(self.store.workspace_root, db_path=self.db_path).rebuild(
                    conn=conn
                )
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
        if not self.store.memory_dir.is_dir() and not self.db_path.is_file():
            return []

        def _sync_and_query() -> list[tuple[int, float, str]]:
            with closing(self._connect()) as conn:
                self._sync(conn)
                rows = conn.execute(
                    "SELECT facts_fts.id, bm25(facts_fts, 2.0, 1.0) AS rank, "
                    "COALESCE(files.path, '') "
                    "FROM facts_fts LEFT JOIN files ON files.id = facts_fts.id "
                    "WHERE facts_fts MATCH ? "
                    "ORDER BY rank ASC LIMIT ?",
                    (fts_query, limit),
                ).fetchall()
            return [(int(row[0]), float(row[1]), str(row[2])) for row in rows]

        try:
            matched = _sync_and_query()
        except sqlite3.DatabaseError as exc:
            self._recover_corrupt_db(exc)
            matched = _sync_and_query()

        results: list[MemorySearchResult] = []
        missing_detected = False
        for fact_id, raw_rank, rel_path in matched:
            if not rel_path:
                missing_detected = True
                continue
            fact_path = self.store.workspace_root / rel_path
            if not fact_path.is_file():
                missing_detected = True
                continue
            fact = parse_fact_file(fact_path)
            if fact is None:
                missing_detected = True
                continue
            results.append(
                MemorySearchResult(
                    id=fact.id,
                    text=fact.text,
                    tags=fact.tags,
                    score=relevance_from_bm25(raw_rank),
                    created=fact.created,
                    updated=fact.updated,
                    hits=fact.hits,
                    last_used=fact.last_used,
                )
            )
        if missing_detected:
            self.reindex()
        return results
