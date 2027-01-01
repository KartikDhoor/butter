"""Backup store and persistent undo index for pre-write file copies.

Per Part 3 Section 8.5 & Section 13:
- Saves pre-write copies to `<workspace>/.butter/backups/<session>/<n>-<relpath>`
- Persists the undo stack in `<workspace>/.butter/backups/index.json`
- Auto-creates `<workspace>/.butter/.gitignore` containing `*`
- Supports restoring the latest backup and pruning unreferenced backups > 14 days old.

Session 7.11 adds `task_id`, `action`, and `post_hash` to every index entry so
`/undo --task` can revert a whole multi-file task, including created files.
"""

from __future__ import annotations

import difflib
import json
import os
import shutil
import time
from dataclasses import dataclass, replace
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from butter.permissions.guard import WorkspaceGuard
from butter.tools.staleness import file_sha256


@dataclass(frozen=True)
class BackupEntry:
    """Single entry in the persistent backup undo stack."""

    id: int
    session_id: str
    target_path: str
    backup_path: str | None
    existed: bool
    created_at: str
    tool_name: str = "write_file"
    task_id: str | None = None
    action: str = "modified"
    post_hash: str | None = None

    def to_dict(self) -> dict[str, Any]:
        """Serialize BackupEntry to a JSON-compatible dict."""
        return {
            "id": self.id,
            "session_id": self.session_id,
            "target_path": self.target_path,
            "backup_path": self.backup_path,
            "existed": self.existed,
            "created_at": self.created_at,
            "tool_name": self.tool_name,
            "task_id": self.task_id,
            "action": self.action,
            "post_hash": self.post_hash,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> BackupEntry:
        """Deserialize BackupEntry from a dict (older entries have no task fields)."""
        existed = bool(data["existed"])
        return cls(
            id=int(data["id"]),
            session_id=str(data["session_id"]),
            target_path=str(data["target_path"]),
            backup_path=data.get("backup_path"),
            existed=existed,
            created_at=str(data["created_at"]),
            tool_name=str(data.get("tool_name", "write_file")),
            task_id=str(data["task_id"]) if data.get("task_id") else None,
            action=str(data.get("action") or ("modified" if existed else "created")),
            post_hash=str(data["post_hash"]) if data.get("post_hash") else None,
        )


class BackupStore:
    """Manages pre-write backups and the `.butter/backups/index.json` undo stack."""

    def __init__(
        self,
        workspace_root: str | Path,
        session_id: str | None = None,
    ) -> None:
        self.workspace_root = Path(workspace_root).resolve()
        self.butter_dir = self.workspace_root / ".butter"
        self.backups_dir = self.butter_dir / "backups"
        self.index_path = self.backups_dir / "index.json"
        self.session_id = session_id or datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
        self.task_id: str | None = None
        self.last_task_id: str | None = None

        self.backups_dir.mkdir(parents=True, exist_ok=True)
        self._ensure_gitignore()

    def _ensure_gitignore(self) -> None:
        """Create `<workspace>/.butter/.gitignore` containing `*` if missing."""
        gitignore_path = self.butter_dir / ".gitignore"
        if not gitignore_path.exists():
            gitignore_path.write_text("*\n", encoding="utf-8")

    # -- task scope --------------------------------------------------------

    def begin_task(self, task_id: str) -> None:
        """Tag later backups with `task_id`."""
        self.task_id = task_id

    def end_task(self) -> None:
        """Finish the current task and remember its id for `/undo --task`."""
        if self.task_id:
            self.last_task_id = self.task_id
        self.task_id = None

    def current_task_id(self) -> str | None:
        """Return the id of the running task, if any."""
        return self.task_id

    def task_entries(self, task_id: str) -> list[BackupEntry]:
        """Return every index entry recorded for `task_id`."""
        return [entry for entry in self._load_index() if entry.task_id == task_id]

    # -- index -------------------------------------------------------------

    def _load_index(self) -> list[BackupEntry]:
        """Load the undo stack from `index.json` (empty list if missing)."""
        if not self.index_path.exists():
            return []
        raw = json.loads(self.index_path.read_text(encoding="utf-8"))
        entries_raw = raw.get("entries", [])
        return [BackupEntry.from_dict(item) for item in entries_raw]

    def _save_index(self, entries: list[BackupEntry]) -> None:
        """Persist the undo stack atomically via temp-file + os.replace."""
        self.backups_dir.mkdir(parents=True, exist_ok=True)
        payload = {
            "version": 1,
            "entries": [entry.to_dict() for entry in entries],
        }
        tmp_path = self.backups_dir / f".index.{os.getpid()}.tmp"
        tmp_path.write_text(json.dumps(payload, indent=2), encoding="utf-8")
        os.replace(tmp_path, self.index_path)

    def _update_entry(self, updated: BackupEntry) -> None:
        """Replace one entry in the index with `updated`."""
        entries = self._load_index()
        for index, entry in enumerate(entries):
            if entry.id == updated.id:
                entries[index] = updated
                break
        else:
            entries.append(updated)
        self._save_index(entries)

    def _remove_entry(self, entry: BackupEntry) -> None:
        """Drop one entry from the index without touching the workspace file."""
        entries = [item for item in self._load_index() if item.id != entry.id]
        self._save_index(entries)

    # -- writes ------------------------------------------------------------

    def create_backup(
        self,
        target_file: str | Path,
        tool_name: str = "write_file",
        task_id: str | None = None,
    ) -> BackupEntry:
        """Copy `target_file` (if it exists) before a write/edit and push to index."""
        resolved = WorkspaceGuard(self.workspace_root).resolve_inside(str(target_file))

        relpath = resolved.relative_to(self.workspace_root).as_posix()
        entries = self._load_index()
        next_id = (max(e.id for e in entries) + 1) if entries else 1

        backup_rel: str | None = None
        existed = resolved.exists() and resolved.is_file()
        if existed:
            backup_rel = f"{self.session_id}/{next_id}-{relpath}"
            dest = self.backups_dir / backup_rel
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(resolved, dest)

        entry = BackupEntry(
            id=next_id,
            session_id=self.session_id,
            target_path=relpath,
            backup_path=backup_rel,
            existed=existed,
            created_at=datetime.now(timezone.utc).isoformat(),
            tool_name=tool_name,
            task_id=task_id if task_id is not None else self.task_id,
            action="modified" if existed else "created",
        )
        entries.append(entry)
        self._save_index(entries)
        return entry

    def record_write(self, entry: BackupEntry, target_file: str | Path) -> BackupEntry:
        """Store the post-write content hash so task undo can spot later hand edits."""
        resolved = (self.workspace_root / entry.target_path).resolve()
        try:
            digest = file_sha256(resolved)
        except OSError:
            digest = None
        updated = replace(entry, post_hash=digest)
        self._update_entry(updated)
        return updated

    def discard_backup(self, entry: BackupEntry) -> BackupEntry:
        """Undo a just-finished write and remove its index entry (syntax rollback)."""
        self._restore_entry(entry)
        self._remove_entry(entry)
        if entry.backup_path:
            try:
                (self.backups_dir / entry.backup_path).unlink(missing_ok=True)
            except OSError:
                pass
        return entry

    # -- previews ----------------------------------------------------------

    def _latest_entries(self, limit: int | None = 1) -> list[BackupEntry]:
        """Return index entries newest first."""
        entries = self._load_index()
        ordered = list(reversed(entries))
        if limit is not None:
            return ordered[:limit]
        return ordered

    def _diff_for_entry(self, entry: BackupEntry) -> str:
        """Render the diff that restoring `entry` would produce."""
        target = (self.workspace_root / entry.target_path).resolve()
        current_text = (
            target.read_text(encoding="utf-8", errors="replace")
            if target.exists() and target.is_file()
            else ""
        )

        if entry.existed and entry.backup_path:
            src = (self.backups_dir / entry.backup_path).resolve()
            if not src.exists():
                raise FileNotFoundError(f"Backup file missing: {src}")
            restored_text = src.read_text(encoding="utf-8", errors="replace")
            diff_lines = [
                dl if dl.endswith("\n") else dl + "\n\\ No newline at end of file\n"
                for dl in difflib.unified_diff(
                    current_text.splitlines(keepends=True),
                    restored_text.splitlines(keepends=True),
                    fromfile=f"current/{entry.target_path}",
                    tofile=f"restored/{entry.target_path}",
                )
            ]
            return (
                "".join(diff_lines).rstrip()
                if diff_lines
                else f"{entry.target_path}: no differences from backup"
            )

        diff_lines = [
            dl if dl.endswith("\n") else dl + "\n\\ No newline at end of file\n"
            for dl in difflib.unified_diff(
                current_text.splitlines(keepends=True),
                [],
                fromfile=f"current/{entry.target_path}",
                tofile="/dev/null (delete newly created file)",
            )
        ]
        return (
            "".join(diff_lines).rstrip()
            if diff_lines
            else f"Delete newly created file: {entry.target_path}"
        )

    def preview_restore_latest(self) -> tuple[BackupEntry, str] | None:
        """Return (latest_entry, unified_diff) showing what /undo will change."""
        entry = self.peek_latest()
        if entry is None:
            return None
        return entry, self._diff_for_entry(entry)

    def _externally_changed(self, entry: BackupEntry) -> bool:
        """Return True when the file changed after the task wrote it."""
        if not entry.post_hash:
            return False
        target = (self.workspace_root / entry.target_path).resolve()
        if not target.exists():
            # A created file that is already gone needs no deletion.
            return entry.action != "created"
        try:
            return file_sha256(target) != entry.post_hash
        except OSError:
            return False

    def preview_restore_task(self, task_id: str) -> tuple[str, list[str]] | None:
        """Return (combined_diff, skipped_paths) for every entry of `task_id`."""
        entries = self.task_entries(task_id)
        if not entries:
            return None
        chunks: list[str] = []
        skipped: list[str] = []
        for entry in reversed(entries):
            if self._externally_changed(entry):
                skipped.append(entry.target_path)
                continue
            chunks.append(self._diff_for_entry(entry))
        return "\n".join(chunks), skipped

    # -- restores ----------------------------------------------------------

    def _restore_entry(self, entry: BackupEntry) -> None:
        """Restore one entry's pre-write state (copy back or delete)."""
        target = (self.workspace_root / entry.target_path).resolve()

        if entry.existed and entry.backup_path:
            src = (self.backups_dir / entry.backup_path).resolve()
            if not src.exists():
                raise FileNotFoundError(f"Backup file missing: {src}")
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, target)
        elif target.exists():
            target.unlink()

    def restore_latest(self) -> BackupEntry | None:
        """Pop the latest backup entry and restore the workspace file."""
        entries = self._load_index()
        if not entries:
            return None

        entry = entries.pop()
        self._restore_entry(entry)
        self._save_index(entries)
        return entry

    def restore_task(self, task_id: str) -> tuple[list[BackupEntry], list[str]]:
        """Revert every entry of `task_id` newest first; skip externally changed files.

        Each entry leaves the index as soon as its file is restored, so a crash
        in the middle leaves the remaining entries for the next `/undo --task`.
        """
        restored: list[BackupEntry] = []
        skipped: list[str] = []
        for entry in self._latest_entries(limit=None):
            if entry.task_id != task_id:
                continue
            if self._externally_changed(entry):
                skipped.append(entry.target_path)
                continue
            self._restore_entry(entry)
            self._remove_entry(entry)
            restored.append(entry)
        return restored, skipped

    def peek_latest(self) -> BackupEntry | None:
        """Return the most recent backup entry without removing it."""
        entries = self._load_index()
        return entries[-1] if entries else None

    def list_entries(self) -> list[BackupEntry]:
        """Return all entries currently in the undo stack."""
        return self._load_index()

    def prune_old_backups(self, max_age_days: int = 14) -> int:
        """Delete backup files older than `max_age_days` not referenced by index.json."""
        if max_age_days < 0 or not self.backups_dir.exists():
            return 0

        entries = self._load_index()
        referenced = {
            (self.backups_dir / e.backup_path).resolve()
            for e in entries
            if e.backup_path is not None
        }
        cutoff = time.time() - (max_age_days * 86400)
        removed = 0

        for path in list(self.backups_dir.rglob("*")):
            if not path.is_file() or path.resolve() == self.index_path.resolve():
                continue
            if path.resolve() in referenced:
                continue
            if path.stat().st_mtime < cutoff:
                path.unlink()
                removed += 1

        # Clean up empty directories under backups_dir
        for directory in sorted(self.backups_dir.rglob("*"), reverse=True):
            if directory.is_dir() and not any(directory.iterdir()):
                directory.rmdir()

        return removed
