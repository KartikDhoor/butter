"""Unit tests for file-per-fact MarkdownMemoryStore (Session 7.1)."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from butter.memory import Fact, MarkdownMemoryStore, MemoryError
from butter.memory.store import parse_fact_file


def test_add_get_roundtrip_and_slug_naming(tmp_path: Path) -> None:
    """add() creates NNNN-slug.md with front matter and get() round-trips all fields."""
    store = MarkdownMemoryStore(tmp_path)
    fact = store.add(
        "The production server IP is 192.168.1.50",
        tags=["server", "host", "ip"],
        source="user",
    )
    assert isinstance(fact, Fact)
    assert fact.id == 1
    assert fact.source == "user"
    assert fact.tags == ("server", "host", "ip")
    assert fact.hits == 0
    assert fact.last_used == ""
    assert fact.path is not None
    assert fact.path.name.startswith("0001-")
    assert fact.path.suffix == ".md"
    assert fact.path.is_file()

    loaded = store.get(1)
    assert loaded == fact
    assert store.get(999) is None
    assert store.all_ids() == [1]


def test_update_changes_text_tags_and_preserves_created(
    monkeypatch: Any, tmp_path: Path
) -> None:
    """update() changes text/tags and updated timestamp while preserving created."""
    times = iter(["2027-03-15T10:00:00", "2027-03-15T10:05:00"])
    monkeypatch.setattr("butter.memory.store._now_iso", lambda: next(times))

    store = MarkdownMemoryStore(tmp_path)
    fact = store.add("Use pytest -q", tags=["tests"], source="model")
    assert fact.created == "2027-03-15T10:00:00"
    assert fact.updated == "2027-03-15T10:00:00"

    updated = store.update(fact.id, text="Use python -m pytest -q", tags=["tests", "ci"])
    assert updated.created == "2027-03-15T10:00:00"
    assert updated.updated == "2027-03-15T10:05:00"
    assert updated.text == "Use python -m pytest -q"
    assert updated.tags == ("tests", "ci")
    assert store.get(fact.id) == updated

    with pytest.raises(MemoryError, match="Nothing to update"):
        store.update(fact.id)
    with pytest.raises(MemoryError, match="not found"):
        store.update(42, text="missing")


def test_delete_removes_file_and_never_reuses_id(tmp_path: Path) -> None:
    """delete() removes the file and monotonic IDs never reuse deleted IDs."""
    store = MarkdownMemoryStore(tmp_path)
    f1 = store.add("First fact")
    f2 = store.add("Second fact")
    assert f1.id == 1
    assert f2.id == 2

    assert store.delete(1) is True
    assert store.delete(1) is False
    assert f1.path is not None and not f1.path.exists()
    assert store.all_ids() == [2]

    f3 = store.add("Third fact")
    assert f3.id == 3


def test_duplicate_normalized_add_returns_existing_without_writing(
    tmp_path: Path,
) -> None:
    """Adding a normalized duplicate returns the existing Fact and creates no new file."""
    store = MarkdownMemoryStore(tmp_path)
    first = store.add("Use FastAPI routers per resource.", tags=["api"])
    dup = store.add("  use   fastapi routers per resource! ")
    assert dup.id == first.id
    assert dup.path == first.path
    assert store.all_ids() == [1]


def test_validation_rejects_empty_overlong_secrets_frontmatter_and_bad_tags(
    tmp_path: Path,
) -> None:
    """Validator rejects empty, >300 chars, secrets, `---` lines, bad source, and bad tags."""
    store = MarkdownMemoryStore(tmp_path)

    with pytest.raises(MemoryError, match="empty"):
        store.add("   ")

    overlong = "a" * 301
    with pytest.raises(MemoryError, match="300"):
        store.add(overlong)

    with pytest.raises(MemoryError, match="secret"):
        store.add("My key is sk-proj-abcdefghijklmnopqrstuvwxyz123456")

    with pytest.raises(MemoryError, match="---"):
        store.add("hello\n---\nid: 99")

    with pytest.raises(MemoryError, match="Invalid memory source"):
        store.add("valid text", source="unknown")

    with pytest.raises(MemoryError, match="5 tags"):
        store.add("valid text", tags=["t1", "t2", "t3", "t4", "t5", "t6"])

    with pytest.raises(MemoryError, match="24"):
        store.add("valid text", tags=["x" * 25])


def test_parser_tolerates_crlf_bom_and_skips_malformed_files(tmp_path: Path) -> None:
    """Parser reads CRLF + UTF-8 BOM files and skips malformed/unknown files with warnings."""
    store = MarkdownMemoryStore(tmp_path)
    store.memory_dir.mkdir(parents=True, exist_ok=True)

    crlf_bom = store.memory_dir / "0005-windows-note.md"
    crlf_bom.write_bytes(
        (
            "\ufeff---\r\n"
            "id: 5\r\n"
            "created: 2027-03-15T09:00:00\r\n"
            "updated: 2027-03-15T09:00:00\r\n"
            "source: user\r\n"
            "tags: [win, crlf]\r\n"
            "hits: 2\r\n"
            "last_used: 2027-03-15T09:30:00\r\n"
            "extra_key: ignored\r\n"
            "---\r\n"
            "Windows CRLF + BOM fact.\r\n"
        ).encode("utf-8")
    )
    (store.memory_dir / "notes.txt").write_text("stray file", encoding="utf-8")
    (store.memory_dir / "0006-broken.md").write_text("no front matter", encoding="utf-8")
    (store.memory_dir / "0007-unclosed.md").write_text("---\nid: 7\n", encoding="utf-8")
    (store.memory_dir / "0008-empty-body.md").write_text(
        "---\nid: 8\n---\n\n", encoding="utf-8"
    )
    (store.memory_dir / "0009-bad-id.md").write_text(
        "---\nid: abc\n---\nhello\n", encoding="utf-8"
    )

    facts = store.list()
    assert len(facts) == 1
    assert facts[0].id == 5
    assert facts[0].text == "Windows CRLF + BOM fact."
    assert facts[0].tags == ("win", "crlf")
    assert facts[0].hits == 2
    assert len(store.warnings) == 5
    assert parse_fact_file(tmp_path / "does-not-exist.md") is None


def test_crash_mid_write_preserves_existing_fact_and_cleans_tmp(
    monkeypatch: Any, tmp_path: Path
) -> None:
    """Crash between tmp write and os.replace leaves old fact intact and zero .tmp files."""
    store = MarkdownMemoryStore(tmp_path)
    fact = store.add("Original fact", tags=["v1"])
    assert fact.path is not None

    real_replace = os.replace

    def _crash_replace(src: Any, dst: Any) -> None:
        if Path(dst) == fact.path:
            raise OSError("simulated crash before replace")
        real_replace(src, dst)

    monkeypatch.setattr("butter.memory.store.os.replace", _crash_replace)

    with pytest.raises(MemoryError, match="simulated crash before replace"):
        store.update(fact.id, text="Corrupted replacement")

    monkeypatch.undo()
    reloaded = store.get(fact.id)
    assert reloaded is not None
    assert reloaded.text == "Original fact"
    assert [p.name for p in store.memory_dir.iterdir() if p.name.endswith(".tmp")] == []


def test_concurrent_add_from_two_subprocesses(tmp_path: Path) -> None:
    """Two concurrent processes adding facts both succeed with distinct monotonic IDs."""
    script = (
        "import sys; from butter.memory import MarkdownMemoryStore; "
        "s = MarkdownMemoryStore(sys.argv[1]); "
        "f = s.add(sys.argv[2]); print(f.id)"
    )
    p1 = subprocess.Popen(
        [sys.executable, "-c", script, str(tmp_path), "Fact from process one"],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    p2 = subprocess.Popen(
        [sys.executable, "-c", script, str(tmp_path), "Fact from process two"],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    out1, err1 = p1.communicate(timeout=20)
    out2, err2 = p2.communicate(timeout=20)
    assert p1.returncode == 0, err1
    assert p2.returncode == 0, err2

    ids = {int(out1.strip()), int(out2.strip())}
    assert ids == {1, 2}
    store = MarkdownMemoryStore(tmp_path)
    assert store.all_ids() == [1, 2]


def test_store_edge_cases_slug_corrupt_next_id_lock_and_parser(
    monkeypatch: Any, tmp_path: Path
) -> None:
    """Cover punctuation slug, corrupt .next_id, inline list fallback, and lock timeout."""
    store = MarkdownMemoryStore(tmp_path)
    store.memory_dir.mkdir(parents=True, exist_ok=True)
    (store.memory_dir / "subdir").mkdir()
    store.next_id_path.write_text("not-a-number\n", encoding="utf-8")

    # Punctuation-only text falls back to slug "fact", and blank tags are ignored
    f1 = store.add("!!!", tags=["", "alpha", "ALPHA"])
    assert f1.id == 1
    assert f1.path is not None and f1.path.name == "0001-fact.md"
    assert f1.tags == ("alpha",)

    # Front-matter with line missing ':', non-bracket tags, and id: 0 -> rejected
    zero_id = store.memory_dir / "0000-zero.md"
    zero_id.write_text(
        "---\nid: 0\nno_colon_line\ntags: single\n---\nbody\n",
        encoding="utf-8",
    )
    assert parse_fact_file(zero_id) is None

    # Lock timeout when lock file is already held
    store.lock_path.write_text("", encoding="utf-8")
    try:
        with pytest.raises(MemoryError, match="Timed out waiting for memory store lock"):
            with store._locked(timeout_s=0.02):
                pass
    finally:
        store.lock_path.unlink(missing_ok=True)

    # Temp file allocation exhaustion raises MemoryError
    from butter.memory.store import _atomic_write_text

    def _always_exists(*_args: Any, **_kwargs: Any) -> int:
        raise FileExistsError("already exists")

    monkeypatch.setattr("butter.memory.store.os.open", _always_exists)
    assert f1.path is not None
    with pytest.raises(MemoryError, match="Could not allocate temp file"):
        _atomic_write_text(f1.path, "x")
    monkeypatch.undo()

    def _fail_fsync(_fd: int) -> None:
        raise OSError("disk full")

    monkeypatch.setattr("butter.memory.store.os.fsync", _fail_fsync)
    with pytest.raises(MemoryError, match="disk full"):
        _atomic_write_text(f1.path, "x")

