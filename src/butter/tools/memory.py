"""Memory tool (`memory`) for remember/recall/update/forget (Session 7.3)."""

from __future__ import annotations

import re
from typing import Any

from butter.core import Risk, ToolResult
from butter.memory import (
    MarkdownMemoryStore,
    MemoryError,
    MemoryIndex,
    is_fact_line,
    rerank_results,
    resolve_remember_text,
)
from butter.tools.base import Tool

RECALL_MAX_RESULTS = 5
RECALL_MAX_CHARS = 1200
_ANSI_RE = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]")
_CTRL_RE = re.compile(r"[\x00-\x08\x0b-\x1f\x7f-\x9f]")


def _strip_ansi_and_control(text: str) -> str:
    """Strip ANSI escape sequences and C0/C1 control characters from preview text."""
    return _CTRL_RE.sub("", _ANSI_RE.sub("", text))


def migrate_legacy_memory(store: MarkdownMemoryStore) -> tuple[int, str | None]:
    """Migrate `.butter/MEMORY.md` lines into `.butter/memory/` idempotently.

    Keeps hand-edited non-fact lines untouched in `MEMORY.md.imported`.
    """
    legacy_path = store.workspace_root / ".butter" / "MEMORY.md"
    imported_path = store.workspace_root / ".butter" / "MEMORY.md.imported"
    if not legacy_path.is_file():
        return 0, None

    raw = legacy_path.read_text(encoding="utf-8-sig")
    migrated = 0
    skipped = 0
    for line in raw.splitlines():
        if not is_fact_line(line):
            continue
        fact_text = line.strip()[2:].strip()
        if not fact_text:
            continue
        try:
            store.add(fact_text, source="migrated")
            migrated += 1
        except MemoryError:
            skipped += 1

    if not imported_path.exists():
        legacy_path.replace(imported_path)
    else:
        existing = imported_path.read_text(encoding="utf-8")
        suffix = "\n" if existing and not existing.endswith("\n") else ""
        imported_path.write_text(existing + suffix + raw, encoding="utf-8")
        legacy_path.unlink(missing_ok=True)

    note = (
        f"Migrated {migrated} fact(s) from .butter/MEMORY.md to .butter/memory/ "
        f"(kept {imported_path.name}"
        + (f"; skipped {skipped} invalid line(s)" if skipped else "")
        + ")."
    )
    return migrated, note


def fact_mentions_file(text: str) -> bool:
    """Return True if a memory fact references a workspace file or code snippet."""
    if "```" in text:
        return True
    return bool(
        re.search(
            r"\b[\w.-]+\.(?:py|ts|tsx|js|jsx|json|toml|md|txt|html|css|go|rs)\b",
            text,
            re.IGNORECASE,
        )
    )


class MemoryTool(Tool):
    """Store, search, update, or forget durable project facts."""

    name = "memory"
    description = (
        "Remember, recall, update, or forget durable project facts (paths, conventions, "
        "commands, decisions). Write facts as full self-contained sentences "
        "(e.g. 'my editor is vim'), not bare values. Not for task progress; not for code. "
        "Include 2-3 keyword tags (e.g. 'server, host, ip') when saving."
    )
    description_short = "Recall or save durable project facts (not task progress or code)."
    risk = Risk.WRITE
    max_output_chars = RECALL_MAX_CHARS
    parameters = {
        "type": "object",
        "properties": {
            "operation": {
                "type": "string",
                "enum": ["remember", "recall", "update", "forget"],
                "description": "Operation to perform.",
            },
            "text": {
                "type": "string",
                "description": (
                    "Fact text as a full self-contained sentence "
                    "(e.g. 'my editor is vim'), <=300 chars, for remember or update. "
                    "Remember uses `text`, not `query`. "
                    "Never a bare value like 'vim'."
                ),
            },
            "tags": {
                "type": "array",
                "items": {"type": "string"},
                "description": "Optional 2-3 keyword tags for remember or update.",
            },
            "query": {
                "type": "string",
                "description": (
                    "Query for recall lookups (update/forget use `id`); "
                    "remember uses `text`, not `query`."
                ),
            },
            "id": {
                "type": "integer",
                "description": "Fact ID for update or forget.",
            },
        },
        "required": ["operation"],
    }

    def __init__(
        self,
        store: MarkdownMemoryStore,
        index: MemoryIndex | None = None,
    ) -> None:
        self.store = store
        self.index = index or MemoryIndex(store)
        self.hit_tracker: Any = None
        self._on_change: Any = None

    def set_hit_tracker(self, tracker: Any) -> None:
        """Attach the per-task hit buffer (owned by Agent.run)."""
        self.hit_tracker = tracker

    def set_on_change(self, callback: Any) -> None:
        """Attach a callback that runs after a fact add or forget (count cache)."""
        self._on_change = callback

    def _notify_change(self) -> None:
        if callable(self._on_change):
            self._on_change()

    def preview(self, args: dict[str, Any]) -> str:
        """Render ANSI-stripped preview with exact fact text, char count, tags, and source."""
        op = str(args.get("operation", "")).strip()
        if op == "recall":
            query = _strip_ansi_and_control(str(args.get("query", "")))
            return f"memory.recall(query={query!r})"

        def _fmt_tags(raw_tags: Any) -> str:
            if isinstance(raw_tags, (list, tuple)):
                return ", ".join(_strip_ansi_and_control(str(t)) for t in raw_tags)
            return _strip_ansi_and_control(str(raw_tags)) if raw_tags else ""

        if op == "remember":
            resolved, _ = resolve_remember_text(args)
            text = _strip_ansi_and_control(resolved)
            tags_str = _fmt_tags(args.get("tags"))
            return (
                f"memory.remember -> save fact ({len(text)} chars, source=model, "
                f"tags=[{tags_str}]):\n{text}"
            )
        if op == "update":
            fact_id = args.get("id")
            new_text = _strip_ansi_and_control(str(args.get("text", "")))
            existing = self.store.get(int(fact_id)) if isinstance(fact_id, int) else None
            source = existing.source if existing is not None else "model"
            raw_tags = args.get("tags") if args.get("tags") is not None else (
                existing.tags if existing is not None else ()
            )
            tags_str = _fmt_tags(raw_tags)
            old_line = (
                f"old: {_strip_ansi_and_control(existing.text)}\n"
                if existing is not None
                else ""
            )
            return (
                f"memory.update(id={fact_id}, {len(new_text)} chars, source={source}, "
                f"tags=[{tags_str}]):\n{old_line}new: {new_text}"
            )
        if op == "forget":
            fact_id = args.get("id")
            existing = self.store.get(int(fact_id)) if isinstance(fact_id, int) else None
            fact_line = (
                _strip_ansi_and_control(existing.text)
                if existing is not None
                else "<not found>"
            )
            source = existing.source if existing is not None else "unknown"
            tags_str = _fmt_tags(existing.tags if existing is not None else ())
            return (
                f"memory.forget(id={fact_id}) -> delete fact ({len(fact_line)} chars, "
                f"source={source}, tags=[{tags_str}]):\n{fact_line}"
            )
        return f"memory(operation={op!r})"

    def execute(self, args: dict[str, Any], context: Any = None) -> ToolResult:
        """Execute one memory operation."""
        op = str(args.get("operation", "")).strip()
        try:
            if op == "recall":
                query = str(args.get("query", "")).strip()
                if not query:
                    return ToolResult(ok=False, output="query is required for recall.")
                all_hits = rerank_results(self.index.search(query, limit=50))
                if not all_hits:
                    return ToolResult(ok=True, output="No matching facts found.")
                lines: list[str] = []
                shown = 0
                shown_ids: list[int] = []
                for hit in all_hits[:RECALL_MAX_RESULTS]:
                    date_str = (hit.updated or hit.created)[:10] or "unknown"
                    stale_note = (
                        " [may be out of date; read the file]"
                        if fact_mentions_file(hit.text)
                        else ""
                    )
                    line = f"{hit.id} | {date_str} | {hit.text}{stale_note}"
                    candidate = "\n".join([*lines, line])
                    if lines and len(candidate) > RECALL_MAX_CHARS - 40:
                        break
                    lines.append(line)
                    shown += 1
                    shown_ids.append(hit.id)
                if self.hit_tracker is not None:
                    for fact_id in shown_ids:
                        self.hit_tracker.mark(fact_id)
                omitted = len(all_hits) - shown
                if omitted > 0:
                    lines.append(f"... ({omitted} more matching fact(s) omitted)")
                return ToolResult(ok=True, output="\n".join(lines))

            if op == "remember":
                text, invalid = resolve_remember_text(args)
                if invalid:
                    return ToolResult(
                        ok=False,
                        output=(
                            f"{invalid} To save a new fact use operation='remember' with "
                            "text='...'; update needs id and text."
                        ),
                    )
                if fact_mentions_file(text):
                    return ToolResult(
                        ok=False,
                        output=(
                            "Do not store descriptions or contents of project files in memory; "
                            "read the file on disk instead."
                        ),
                    )
                tags = args.get("tags")
                fact = self.store.add(text, tags=tags, source="model")
                self.index.reindex()
                self._notify_change()
                return ToolResult(
                    ok=True,
                    output=f"Saved fact {fact.id}: {fact.text}",
                )

            if op == "update":
                raw_id = args.get("id")
                if not isinstance(raw_id, int):
                    return ToolResult(
                        ok=False,
                        output=(
                            "id (integer) is required for update; call memory(operation='recall') "
                            "first to get ids, or use operation='remember' with text='...' for a "
                            "new fact."
                        ),
                    )
                raw_text = args.get("text")
                if raw_text is not None and fact_mentions_file(str(raw_text)):
                    return ToolResult(
                        ok=False,
                        output=(
                            "Do not store descriptions or contents of project files in memory; "
                            "read the file on disk instead."
                        ),
                    )
                tags = args.get("tags")
                fact = self.store.update(
                    raw_id,
                    text=str(raw_text) if raw_text is not None else None,
                    tags=tags,
                )
                self.index.reindex()
                return ToolResult(
                    ok=True,
                    output=f"Updated fact {fact.id}: {fact.text}",
                )

            if op == "forget":
                raw_id = args.get("id")
                if not isinstance(raw_id, int):
                    return ToolResult(ok=False, output="id (integer) is required for forget.")
                existing = self.store.get(raw_id)
                deleted = self.store.delete(raw_id)
                if not deleted:
                    return ToolResult(ok=False, output=f"Memory fact {raw_id} not found.")
                self.index.reindex()
                self._notify_change()
                text_note = f" ({existing.text})" if existing is not None else ""
                return ToolResult(ok=True, output=f"Forgot fact {raw_id}{text_note}.")

            return ToolResult(ok=False, output=f"Unknown memory operation: {op!r}")
        except MemoryError as exc:
            return ToolResult(ok=False, output=str(exc))
