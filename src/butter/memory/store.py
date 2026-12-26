"""File-per-fact markdown memory store in `.butter/memory/` (Session 7.1)."""

from __future__ import annotations

import builtins
import logging
import os
import re
import time
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

from butter.memory.legacy import MAX_FACT_CHARS, MemoryError, normalize_fact
from butter.session.audit import mask_secrets

logger = logging.getLogger(__name__)

MEMORY_DIR_RELATIVE = Path(".butter") / "memory"
NEXT_ID_FILENAME = ".next_id"
LOCK_FILENAME = ".lock"
MAX_SLUG_CHARS = 40
MAX_TAGS = 5
MAX_TAG_CHARS = 24
VALID_SOURCES = frozenset({"user", "model", "migrated"})
_FACT_FILE_RE = re.compile(r"^(\d{4,})-[a-z0-9-]+\.md$")


@dataclass(frozen=True)
class Fact:
    """One durable memory fact stored as a markdown file."""

    id: int
    text: str
    created: str
    updated: str
    source: str
    tags: tuple[str, ...] = ()
    hits: int = 0
    last_used: str = ""
    path: Path | None = None


def _now_iso() -> str:
    """Return local-free UTC ISO timestamp rounded to seconds."""
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S")


def _slugify(text: str, max_len: int = MAX_SLUG_CHARS) -> str:
    """Build a short lowercase ASCII slug from the first words of text."""
    words = re.findall(r"[a-z0-9]+", text.lower())
    if not words:
        return "fact"
    slug = "-".join(words)[:max_len].strip("-")
    return slug or "fact"


def _atomic_write_text(target: Path, content: str) -> None:
    """Atomically write UTF-8 text using an exclusive temp file + fsync + os.replace."""
    target.parent.mkdir(parents=True, exist_ok=True)
    pid = os.getpid()
    tmp_path: Path | None = None
    fd = -1
    for seq in range(100):
        candidate = target.parent / f".{target.name}.{pid}.{seq}.tmp"
        try:
            fd = os.open(
                str(candidate),
                os.O_CREAT | os.O_EXCL | os.O_WRONLY,
                0o600,
            )
            tmp_path = candidate
            break
        except FileExistsError:
            continue
    if tmp_path is None or fd < 0:
        raise MemoryError(f"Could not allocate temp file for {target.name}")

    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="") as handle:
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_path, target)
    except BaseException as exc:
        try:
            tmp_path.unlink(missing_ok=True)
        except OSError:
            pass
        if isinstance(exc, OSError):
            raise MemoryError(f"Could not write {target.name}: {exc}") from exc
        raise


def _parse_inline_list(raw: str) -> tuple[str, ...]:
    """Parse `[a, b, c]` inline front-matter list."""
    text = raw.strip()
    if text.startswith("[") and text.endswith("]"):
        inner = text[1:-1].strip()
        if not inner:
            return ()
        return tuple(item.strip() for item in inner.split(",") if item.strip())
    return (text,) if text else ()


def parse_fact_text(raw: str, path: Path | None = None) -> Fact | None:
    """Parse markdown front matter and body text into a Fact."""
    lines = raw.splitlines()
    if not lines or lines[0].strip() != "---":
        return None
    end_idx = -1
    for idx in range(1, len(lines)):
        if lines[idx].strip() == "---":
            end_idx = idx
            break
    if end_idx < 0:
        return None

    meta: dict[str, str] = {}
    for line in lines[1:end_idx]:
        if ":" not in line:
            continue
        key, value = line.split(":", 1)
        meta[key.strip()] = value.strip()

    body = "\n".join(lines[end_idx + 1 :]).strip()
    if not body:
        return None
    try:
        fact_id = int(meta["id"])
        hits = int(meta.get("hits", "0") or "0")
    except (KeyError, ValueError):
        return None
    if fact_id < 1:
        return None

    return Fact(
        id=fact_id,
        text=body,
        created=meta.get("created", ""),
        updated=meta.get("updated", ""),
        source=meta.get("source", "user") or "user",
        tags=_parse_inline_list(meta.get("tags", "")),
        hits=max(0, hits),
        last_used=meta.get("last_used", ""),
        path=path,
    )


def parse_fact_file(path: Path) -> Fact | None:
    """Parse one `NNNN-slug.md` file. Return None on malformed front matter."""
    try:
        raw = path.read_text(encoding="utf-8-sig")
    except OSError:
        return None
    return parse_fact_text(raw, path=path)


def format_fact_file(fact: Fact) -> str:
    """Serialize a Fact to markdown with `---` front matter."""
    tags_str = ", ".join(fact.tags)
    return (
        "---\n"
        f"id: {fact.id}\n"
        f"created: {fact.created}\n"
        f"updated: {fact.updated}\n"
        f"source: {fact.source}\n"
        f"tags: [{tags_str}]\n"
        f"hits: {fact.hits}\n"
        f"last_used: {fact.last_used}\n"
        "---\n"
        f"{fact.text}\n"
    )


def validate_fact_text(text: str) -> str:
    """Validate and normalize fact body; raise MemoryError on any violation."""
    if not text or not text.strip():
        raise MemoryError("Fact text cannot be empty.")
    for line in text.splitlines():
        if line.lstrip().startswith("---"):
            raise MemoryError(
                "Fact text cannot contain a line starting with '---' (breaks front matter)."
            )
    cleaned = " ".join(text.split())
    if len(cleaned) > MAX_FACT_CHARS:
        raise MemoryError(
            f"Fact is {len(cleaned)} characters; the limit is {MAX_FACT_CHARS} characters."
        )
    if mask_secrets(cleaned) != cleaned:
        raise MemoryError(
            "This fact looks like a secret key or token. Do not save keys in memory."
        )
    return cleaned


def validate_tags(tags: Iterable[str] | None) -> tuple[str, ...]:
    """Validate up to 5 tags of at most 24 characters each."""
    if tags is None:
        return ()
    result: list[str] = []
    seen: set[str] = set()
    for raw in tags:
        tag = " ".join(str(raw).split()).replace(",", "")
        if not tag:
            continue
        if len(tag) > MAX_TAG_CHARS:
            raise MemoryError(
                f"Tag '{tag}' is {len(tag)} characters; the limit is {MAX_TAG_CHARS}."
            )
        lower = tag.lower()
        if lower not in seen:
            seen.add(lower)
            result.append(tag)
        if len(result) > MAX_TAGS:
            raise MemoryError(f"At most {MAX_TAGS} tags are allowed per fact.")
    return tuple(result)


class MarkdownMemoryStore:
    """Manages one-file-per-fact markdown memories in `<workspace>/.butter/memory/`."""

    def __init__(self, workspace_root: str | Path) -> None:
        self.workspace_root = Path(workspace_root).resolve()
        self.memory_dir = self.workspace_root / MEMORY_DIR_RELATIVE
        self.next_id_path = self.memory_dir / NEXT_ID_FILENAME
        self.lock_path = self.memory_dir / LOCK_FILENAME
        self.warnings: list[str] = []

    @contextmanager
    def _locked(self, timeout_s: float = 5.0) -> Iterator[None]:
        """Acquire a cooperative lock file for concurrent multi-process writes."""
        self.memory_dir.mkdir(parents=True, exist_ok=True)
        deadline = time.monotonic() + timeout_s
        fd = -1
        while True:
            try:
                fd = os.open(
                    str(self.lock_path),
                    os.O_CREAT | os.O_EXCL | os.O_WRONLY,
                    0o600,
                )
                break
            except FileExistsError:
                if time.monotonic() >= deadline:
                    raise MemoryError("Timed out waiting for memory store lock.")
                time.sleep(0.01)
        try:
            os.close(fd)
            yield
        finally:
            try:
                self.lock_path.unlink(missing_ok=True)
            except OSError:
                pass

    def _allocate_id(self) -> int:
        """Return next monotonic fact ID and persist `.next_id`."""
        current = 1
        if self.next_id_path.is_file():
            try:
                current = max(1, int(self.next_id_path.read_text(encoding="utf-8").strip()))
            except (OSError, ValueError):
                current = 1
        existing = self.all_ids()
        if existing:
            current = max(current, max(existing) + 1)
        _atomic_write_text(self.next_id_path, f"{current + 1}\n")
        return current

    def list(self) -> builtins.list[Fact]:
        """Return all valid facts sorted by id, skipping malformed files with warnings."""
        self.warnings = []
        if not self.memory_dir.is_dir():
            return []
        facts: list[Fact] = []
        for entry in sorted(self.memory_dir.iterdir(), key=lambda p: p.name):
            if entry.name.startswith(".") or entry.is_dir():
                continue
            if entry.suffix.lower() != ".md" or not _FACT_FILE_RE.match(entry.name):
                msg = f"Skipping unknown file in memory store: {entry.name}"
                self.warnings.append(msg)
                logger.warning(msg)
                continue
            fact = parse_fact_file(entry)
            if fact is None:
                msg = f"Skipping malformed memory file: {entry.name}"
                self.warnings.append(msg)
                logger.warning(msg)
                continue
            facts.append(fact)
        facts.sort(key=lambda f: f.id)
        return facts

    def all_ids(self) -> builtins.list[int]:
        """Return all stored fact IDs in ascending order."""
        return [fact.id for fact in self.list()]

    def _path_for_id(self, fact_id: int) -> Path | None:
        """Find the fact file whose name starts with the zero-padded id prefix."""
        if fact_id < 1 or not self.memory_dir.is_dir():
            return None
        prefix = f"{fact_id:04d}-"
        try:
            entries = sorted(self.memory_dir.iterdir(), key=lambda p: p.name)
        except OSError:
            return None
        for entry in entries:
            if (
                entry.name.startswith(prefix)
                and entry.suffix.lower() == ".md"
                and _FACT_FILE_RE.match(entry.name)
            ):
                return entry
        return None

    def get(self, fact_id: int) -> Fact | None:
        """Return the Fact with `fact_id` by reading only its file, or None."""
        path = self._path_for_id(fact_id)
        if path is None:
            return None
        fact = parse_fact_file(path)
        if fact is None or fact.id != fact_id:
            return None
        return fact

    def add(
        self,
        text: str,
        tags: Iterable[str] | None = None,
        source: str = "user",
    ) -> Fact:
        """Add a new fact file or return the existing Fact on normalized duplicate."""
        if source not in VALID_SOURCES:
            raise MemoryError(f"Invalid memory source: {source!r}")
        cleaned = validate_fact_text(text)
        clean_tags = validate_tags(tags)
        wanted = normalize_fact(cleaned)

        with self._locked():
            for existing in self.list():
                if normalize_fact(existing.text) == wanted:
                    return existing

            fact_id = self._allocate_id()
            now = _now_iso()
            slug = _slugify(cleaned)
            target = self.memory_dir / f"{fact_id:04d}-{slug}.md"
            fact = Fact(
                id=fact_id,
                text=cleaned,
                created=now,
                updated=now,
                source=source,
                tags=clean_tags,
                hits=0,
                last_used="",
                path=target,
            )
            _atomic_write_text(target, format_fact_file(fact))
            return fact

    def update(
        self,
        fact_id: int,
        text: str | None = None,
        tags: Iterable[str] | None = None,
    ) -> Fact:
        """Update an existing fact's text and/or tags while preserving `created`."""
        if text is None and tags is None:
            raise MemoryError("Nothing to update: provide text or tags.")
        new_text = validate_fact_text(text) if text is not None else None
        new_tags = validate_tags(tags) if tags is not None else None

        with self._locked():
            existing = self.get(fact_id)
            if existing is None or existing.path is None:
                raise MemoryError(f"Memory fact {fact_id} not found.")
            updated = Fact(
                id=existing.id,
                text=new_text if new_text is not None else existing.text,
                created=existing.created,
                updated=_now_iso(),
                source=existing.source,
                tags=new_tags if new_tags is not None else existing.tags,
                hits=existing.hits,
                last_used=existing.last_used,
                path=existing.path,
            )
            _atomic_write_text(existing.path, format_fact_file(updated))
            return updated

    def delete(self, fact_id: int) -> bool:
        """Delete a fact file by ID without reusing its ID."""
        with self._locked():
            existing = self.get(fact_id)
            if existing is None or existing.path is None:
                return False
            existing.path.unlink(missing_ok=True)
            return True

    def set_tags(self, fact_id: int, tags: Iterable[str]) -> Fact:
        """Replace a fact's tags atomically, preserving text and timestamps."""
        clean_tags = validate_tags(tags)
        with self._locked():
            existing = self.get(fact_id)
            if existing is None or existing.path is None:
                raise MemoryError(f"Memory fact {fact_id} not found.")
            updated = Fact(
                id=existing.id,
                text=existing.text,
                created=existing.created,
                updated=existing.updated,
                source=existing.source,
                tags=clean_tags,
                hits=existing.hits,
                last_used=existing.last_used,
                path=existing.path,
            )
            _atomic_write_text(existing.path, format_fact_file(updated))
            return updated

    def record_hit(self, fact_id: int, when: str | None = None) -> Fact | None:
        """Re-read a fact, increment `hits`, set `last_used`, and write atomically."""
        stamp = when if when else _now_iso()
        with self._locked():
            existing = self.get(fact_id)
            if existing is None or existing.path is None:
                return None
            updated = Fact(
                id=existing.id,
                text=existing.text,
                created=existing.created,
                updated=existing.updated,
                source=existing.source,
                tags=existing.tags,
                hits=existing.hits + 1,
                last_used=stamp,
                path=existing.path,
            )
            _atomic_write_text(existing.path, format_fact_file(updated))
            return updated
