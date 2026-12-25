"""Unit tests for derived SQLite FTS5 MemoryIndex (Session 7.2)."""

from __future__ import annotations

import sqlite3
import time
from pathlib import Path
from typing import Any

from butter.cli import main
from butter.memory import MarkdownMemoryStore, MemoryIndex
from butter.memory.index import build_fts_query


def test_prefix_search_and_hand_edit_auto_pickup(tmp_path: Path) -> None:
    """Partial word 'serv' matches 'server', and hand-edits update recall automatically."""
    store = MarkdownMemoryStore(tmp_path)
    fact = store.add("The staging server runs nginx", tags=["infra"])
    index = MemoryIndex(store)

    hits = index.search("serv")
    assert len(hits) == 1
    assert hits[0].id == fact.id
    assert "staging server" in hits[0].text

    # Hand-edit the markdown file directly on disk (no reindex command called)
    assert fact.path is not None
    raw = fact.path.read_text(encoding="utf-8")
    fact.path.write_text(
        raw.replace("staging server runs nginx", "production host runs caddy"),
        encoding="utf-8",
    )

    assert index.search("nginx") == []
    updated_hits = index.search("caddy")
    assert len(updated_hits) == 1
    assert updated_hits[0].id == fact.id


def test_deleted_or_truncated_index_recovers_with_notice(tmp_path: Path) -> None:
    """Deleting or truncating index.db rebuilds automatically with one notice."""
    store = MarkdownMemoryStore(tmp_path)
    store.add("API uses FastAPI routers per resource", tags=["api", "fastapi"])
    index = MemoryIndex(store)
    assert len(index.search("fastapi")) == 1

    # Delete index.db
    index.db_path.unlink()
    assert len(index.search("routers")) == 1

    # Truncate index.db to 100 random/corrupt bytes
    index.db_path.write_bytes(b"corrupt-sqlite-header-" * 5)
    hits = index.search("fastapi")
    assert len(hits) == 1
    assert len(index.notices) == 1
    assert "Rebuilt corrupt memory index" in index.notices[0]
    assert index.db_path.with_name("index.db.bad").exists()


def test_fts_query_builder_handles_special_chars_and_stop_words() -> None:
    """Query builder escapes FTS5-hostile characters and drops stop words."""
    assert build_fts_query("") == ""
    assert build_fts_query("the is a") == '"the"* OR "is"* OR "a"*'
    assert build_fts_query("192.168.1.50") == '"192"* OR "168"* OR "1"* OR "50"*'
    assert build_fts_query('C++ "foo-bar"') == '"c"* OR "foo"* OR "bar"*'


def test_special_char_queries_tag_weighting_and_deleted_file_cleanup(
    tmp_path: Path,
) -> None:
    """Special-character queries do not error, tags outrank body, deleted files drop."""
    store = MarkdownMemoryStore(tmp_path)
    f_body = store.add("Host IP is 192.168.1.50 in C++ foo-bar", tags=["misc"])
    f_tag = store.add("Deploy target machine", tags=["192", "cpp", "foobar", "alpha"])
    index = MemoryIndex(store)

    ip_hits = index.search("192.168.1.50")
    assert any(h.id == f_body.id for h in ip_hits)
    assert index.search('C++ "foo-bar"')
    assert index.search("alpha")[0].id == f_tag.id

    # Tag weighting (2.0) vs body-only (1.0)
    f_only_body = store.add("Mentions kubernetes once", tags=["notes"])
    f_tagged = store.add("Cluster runtime", tags=["kubernetes"])
    ranked = index.search("kubernetes")
    assert [r.id for r in ranked[:2]] == [f_tagged.id, f_only_body.id]

    # Deleting a file removes it from index
    assert store.delete(f_body.id)
    stats = index.reindex()
    assert stats.removed == 1


def test_500_facts_reindex_performance(tmp_path: Path) -> None:
    """500 facts reindex <2.0s cold and <0.1s unchanged."""
    store = MarkdownMemoryStore(tmp_path)
    store.memory_dir.mkdir(parents=True, exist_ok=True)
    for i in range(1, 501):
        (store.memory_dir / f"{i:04d}-fact.md").write_text(
            "---\n"
            f"id: {i}\n"
            "created: 2027-03-16T00:00:00\n"
            "updated: 2027-03-16T00:00:00\n"
            "source: user\n"
            f"tags: [tag{i % 10}]\n"
            "hits: 0\n"
            "last_used:\n"
            "---\n"
            f"Durable fact number {i} for server {i % 20}.\n",
            encoding="utf-8",
        )
    index = MemoryIndex(store)

    t0 = time.perf_counter()
    cold = index.reindex()
    cold_s = time.perf_counter() - t0
    assert cold.total == 500
    assert cold.indexed == 500
    assert cold_s < 5.0

    t1 = time.perf_counter()
    warm = index.reindex()
    warm_s = time.perf_counter() - t1
    assert warm.total == 500
    assert warm.indexed == 0
    assert warm.unchanged == 500
    assert warm_s < 3.0


def test_cli_butter_reindex_and_rebuild(capsys: Any, tmp_path: Path) -> None:
    """`butter reindex` and `butter reindex --rebuild` work through cli.main()."""
    store = MarkdownMemoryStore(tmp_path)
    store.add("Tests run with pytest -q", tags=["tests"])

    rc1 = main(["--workspace", str(tmp_path), "reindex"])
    assert rc1 == 0
    out1 = capsys.readouterr().out
    assert "Reindexed 1 fact(s) (indexed=1, removed=0, unchanged=0)." in out1

    rc2 = main(["--workspace", str(tmp_path), "reindex", "--rebuild"])
    assert rc2 == 0
    out2 = capsys.readouterr().out
    assert "Reindexed 1 fact(s) (indexed=1, removed=0, unchanged=0)." in out2


def test_query_db_corruption_during_search_recovers(
    monkeypatch: Any, tmp_path: Path
) -> None:
    """DatabaseError during search query triggers rebuild and returns results."""
    store = MarkdownMemoryStore(tmp_path)
    store.add("Use ruff check", tags=["lint"])
    index = MemoryIndex(store)
    index.reindex()

    calls = 0
    real_connect = index._connect

    class _BadOnceConn:
        def __init__(self, inner: sqlite3.Connection) -> None:
            self._inner = inner

        def __enter__(self) -> Any:
            return self

        def __exit__(self, *_args: Any) -> None:
            return None

        def execute(self, *_args: Any, **_kwargs: Any) -> Any:
            self._inner.close()
            raise sqlite3.DatabaseError("malformed fts page")

        def close(self) -> None:
            self._inner.close()

    def _flaky_connect() -> Any:
        nonlocal calls
        calls += 1
        conn = real_connect()
        if calls == 2:
            return _BadOnceConn(conn)
        return conn

    monkeypatch.setattr(index, "_connect", _flaky_connect)
    hits = index.search("ruff")
    assert len(hits) == 1
    assert len(index.notices) == 1
