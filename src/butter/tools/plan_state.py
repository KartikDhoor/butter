"""Pinned task checklist that survives compaction (Session 7.10).

When a task touches a second distinct file, Butter writes
`.butter/current_plan.md`. The executor maintains the file mechanically on
every write/edit result; the model never edits it. The rendered block sits in
the Pinned zone of the prompt (2%, cap 150 tokens) outside the compaction
zone, so a three-file refactor keeps File 1 in view while it edits File 3.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from butter.tools.backups import BackupStore

PINNED_MAX_TOKENS = 150
CHARS_PER_TOKEN = 4
DONE_STATUSES = {"edited", "created"}
PLAN_RELPATH = ".butter/current_plan.md"
PINNED_HEADER = "Pinned task checklist (maintained automatically; do not redo done files)"


@dataclass
class PlanItem:
    """One file line, or one planned unit line, in the pinned checklist."""

    relpath: str
    status: str = "pending"
    unit_id: str = ""
    description: str = ""

    @property
    def done(self) -> bool:
        """Return True when the file (or unit) is already finished."""
        if self.unit_id:
            return self.status == "done"
        return self.status in DONE_STATUSES

    @property
    def label(self) -> str:
        """Return the text shown for this line without the checkbox."""
        if self.unit_id:
            title = self.description or self.relpath
            return f"{self.unit_id} {title}".rstrip()
        return f"{self.relpath} {self.status}"


class TaskChecklist:
    """Mechanically maintained `.butter/current_plan.md` for the active task."""

    def __init__(
        self,
        workspace_root: str | Path,
        backup_store: BackupStore | None = None,
        max_tokens: int = PINNED_MAX_TOKENS,
    ) -> None:
        self.workspace_root = Path(workspace_root).resolve()
        self.butter_dir = self.workspace_root / ".butter"
        self.path = self.butter_dir / "current_plan.md"
        self.backup_store = backup_store
        self.max_tokens = max_tokens
        self.task_id: str | None = None
        self.goal: str = ""
        self._items: list[PlanItem] = []
        self._active = False
        self.revision = 0

    # -- lifecycle ---------------------------------------------------------

    def begin_task(self, task_id: str) -> None:
        """Start a task with an empty checklist and remove a stale file."""
        self.task_id = task_id
        self.goal = ""
        self._items = []
        self._active = True
        self.revision += 1
        try:
            self.path.unlink(missing_ok=True)
        except OSError:
            pass

    def end_task(self) -> bool:
        """Clear the task and delete the file; return True when a file was removed."""
        self._active = False
        self.task_id = None
        self.goal = ""
        self._items = []
        self.revision += 1
        removed = False
        try:
            if self.path.exists():
                self.path.unlink()
                removed = True
        except OSError:
            removed = False
        return removed

    @property
    def active(self) -> bool:
        """Return True while a task is running."""
        return self._active

    @property
    def items(self) -> tuple[PlanItem, ...]:
        """Return a read-only view of the checklist items."""
        return tuple(self._items)

    # -- mechanical updates ------------------------------------------------

    def _find(self, relpath: str) -> PlanItem | None:
        """Return the item for `relpath`, if present."""
        normalized = relpath.replace("\\", "/")
        for item in self._items:
            if item.relpath == normalized:
                return item
        return None

    def record(self, relpath: str, status: str = "edited") -> bool:
        """Record a changed file; write the plan file once two files exist.

        Returns True when the plan file was written by this call.
        """
        if not self._active or not relpath:
            return False
        normalized = relpath.replace("\\", "/")
        if not self._items and not self.path.exists():
            self._rebuild_from_backups()
        item = self._find(normalized)
        if item is None:
            self._items.append(PlanItem(relpath=normalized, status=status))
        else:
            item.status = status
        if len(self._items) < 2 and not self.path.exists():
            # A single-file task never creates the file.
            return False
        self._write()
        self.revision += 1
        return True

    def add_target(self, relpath: str) -> bool:
        """Add a planned target file as pending; returns True when written."""
        if not self._active or not relpath:
            return False
        normalized = relpath.replace("\\", "/")
        if self._find(normalized) is None:
            self._items.append(PlanItem(relpath=normalized, status="pending"))
        if len(self._items) < 2:
            return False
        self._write()
        self.revision += 1
        return True

    # -- planned units (Phase 8, Session 8.3) ------------------------------

    def begin_plan(self, task_id: str, goal: str = "") -> None:
        """Start a planned task: empty checklist, saved goal statement, no file yet."""
        self.begin_task(task_id)
        self.goal = " ".join(goal.split())

    def add_unit(
        self, unit_id: str, files: tuple[str, ...] | list[str], description: str = ""
    ) -> bool:
        """Add one planned unit as a pending checklist line; write when two exist."""
        if not self._active or not unit_id:
            return False
        for item in self._items:
            if item.unit_id == unit_id:
                item.relpath = ", ".join(files)
                item.description = " ".join(description.split())
                return True
        label = ", ".join(files) or unit_id
        self._items.append(
            PlanItem(
                relpath=label,
                status="pending",
                unit_id=unit_id,
                description=" ".join(description.split()),
            )
        )
        self._write()
        self.revision += 1
        return True

    def complete_unit(self, unit_id: str, status: str = "done") -> bool:
        """Set a planned unit's status and write the plan file."""
        if not self._active or not unit_id:
            return False
        for item in self._items:
            if item.unit_id == unit_id:
                item.status = status
                self._write()
                self.revision += 1
                return True
        return False

    def _rebuild_from_backups(self) -> None:
        """Recover item lines from the backup index after an external delete."""
        if self.backup_store is None or self.task_id is None:
            return
        try:
            entries = self.backup_store.task_entries(self.task_id)
        except (OSError, ValueError):
            return
        for entry in entries:
            if self._find(entry.target_path) is None:
                status = "created" if entry.action == "created" else "edited"
                self._items.append(PlanItem(relpath=entry.target_path, status=status))

    def _write(self) -> None:
        """Write `current_plan.md` atomically."""
        self.butter_dir.mkdir(parents=True, exist_ok=True)
        lines = [f"task: {self.task_id or 'unknown'}"]
        if self.goal:
            lines.append(f"goal: {self.goal}")
        for item in self._items:
            mark = "[x]" if item.done else "[ ]"
            if item.unit_id:
                lines.append(f"{mark} {item.label} {item.status}")
            else:
                lines.append(f"{mark} {item.relpath:<28} {item.status}")
        content = "\n".join(lines) + "\n"
        tmp_path = self.butter_dir / f".current_plan.{id(self)}.tmp"
        tmp_path.write_text(content, encoding="utf-8")
        tmp_path.replace(self.path)

    # -- prompt rendering --------------------------------------------------

    def render_pinned(self, max_tokens: int | None = None) -> str:
        """Render the checklist for the pinned prompt block (capped, never summarized)."""
        if not self._items:
            return ""
        budget = (max_tokens if max_tokens is not None else self.max_tokens) * CHARS_PER_TOKEN
        done = [item for item in self._items if item.done]
        pending = [item for item in self._items if not item.done]

        def line_for(item: PlanItem) -> str:
            mark = "[x]" if item.done else "[ ]"
            if item.unit_id:
                return f"{mark} {item.unit_id} {item.relpath} {item.status}"
            return f"{mark} {item.relpath} {item.status}"

        kept_done = list(done)
        collapsed = 0
        while True:
            body = [PINNED_HEADER + ":"]
            if self.goal:
                body.append(f"goal: {self.goal}")
            if collapsed:
                body.append(f"({collapsed} more files done)")
            body.extend(line_for(item) for item in kept_done)
            body.extend(line_for(item) for item in pending)
            text = "\n".join(body)
            if len(text) <= budget or len(kept_done) <= 1:
                return text
            kept_done.pop(0)
            collapsed += 1
