"""Backup store and persistent undo index for pre-write file copies.

Per Part 3 Section 8.5 & Section 13:
- Saves pre-write copies to `<workspace>/.butter/backups/<session>/<n>-<relpath>`
- Persists the undo stack in `<workspace>/.butter/backups/index.json`
- Auto-creates `<workspace>/.butter/.gitignore` containing `*`
- Supports restoring the latest backup and pruning unreferenced backups > 14 days old.
"""

from __future__ import annotations

import difflib
import json
import os
import shutil
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from butter.permissions.guard import WorkspaceGuard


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
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> BackupEntry:
        """Deserialize BackupEntry from a dict."""
        return cls(
            id=int(data["id"]),
            session_id=str(data["session_id"]),
            target_path=str(data["target_path"]),
            backup_path=data.get("backup_path"),
            existed=bool(data["existed"]),
            created_at=str(data["created_at"]),
            tool_name=str(data.get("tool_name", "write_file")),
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

        self.backups_dir.mkdir(parents=True, exist_ok=True)
        self._ensure_gitignore()

    def _ensure_gitignore(self) -> None:
        """Create `<workspace>/.butter/.gitignore` containing `*` if missing."""
        gitignore_path = self.butter_dir / ".gitignore"
        if not gitignore_path.exists():
            gitignore_path.write_text("*\n", encoding="utf-8")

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

    def create_backup(
        self,
        target_file: str | Path,
        tool_name: str = "write_file",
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
        )
        entries.append(entry)
        self._save_index(entries)
        return entry

    def list_entries(self) -> list[BackupEntry]:
        """Return all entries currently in the undo stack."""
        return self._load_index()

    def peek_latest(self) -> BackupEntry | None:
        """Return the most recent backup entry without removing it."""
        entries = self._load_index()
        return entries[-1] if entries else None

    def preview_restore_latest(self) -> tuple[BackupEntry, str] | None:
        """Return (latest_entry, unified_diff) showing what /undo will change."""
        entry = self.peek_latest()
        if entry is None:
            return None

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
            diff_lines = list(
                difflib.unified_diff(
                    current_text.splitlines(keepends=True),
                    restored_text.splitlines(keepends=True),
                    fromfile=f"current/{entry.target_path}",
                    tofile=f"restored/{entry.target_path}",
                )
            )
            diff_str = (
                "".join(diff_lines).rstrip()
                if diff_lines
                else f"{entry.target_path}: no differences from backup"
            )
        else:
            diff_lines = list(
                difflib.unified_diff(
                    current_text.splitlines(keepends=True),
                    [],
                    fromfile=f"current/{entry.target_path}",
                    tofile="/dev/null (delete newly created file)",
                )
            )
            diff_str = (
                "".join(diff_lines).rstrip()
                if diff_lines
                else f"Delete newly created file: {entry.target_path}"
            )

        return entry, diff_str

    def restore_latest(self) -> BackupEntry | None:
        """Pop the latest backup entry and restore the workspace file."""
        entries = self._load_index()
        if not entries:
            return None

        entry = entries.pop()
        target = (self.workspace_root / entry.target_path).resolve()

        if entry.existed and entry.backup_path:
            src = (self.backups_dir / entry.backup_path).resolve()
            if not src.exists():
                raise FileNotFoundError(f"Backup file missing: {src}")
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, target)
        elif target.exists():
            target.unlink()

        self._save_index(entries)
        return entry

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
