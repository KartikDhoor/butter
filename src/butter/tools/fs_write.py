"""File-writing tool with unified diff preview and pre-write backup integration.

Per Part 2 Section 6.2 (T4: write_file) & Part 3 Section 8.5:
- Declares Risk.WRITE, full and short descriptions, explicit path_parameters
- Previews new files (first 40 lines) and existing files (unified diff)
- Enforces 200 KB content cap and creates a BackupStore entry before writing
- Creates parent directories when needed and handles errors as ok=False ToolResults.
"""

from __future__ import annotations

import difflib
import os
import stat
import tempfile
from pathlib import Path
from typing import Any

from butter.core import Risk, ToolResult
from butter.permissions.guard import PathEscape, WorkspaceGuard
from butter.tools.backups import BackupStore
from butter.tools.base import Tool

MAX_WRITE_CONTENT_BYTES = 200 * 1024  # 200 KB per Part 2 Section 6.2
PREVIEW_NEW_FILE_LINES = 40
PREVIEW_DIFF_LINES = 60


def _read_text_preserving_newlines(target: Path) -> str:
    """Read UTF-8 text without universal-newline translation."""
    with target.open("r", encoding="utf-8", errors="replace", newline="") as handle:
        return handle.read()


def _atomic_write_text(target: Path, content: str) -> None:
    """Write UTF-8 text atomically via a sibling temp file + os.replace()."""
    target.parent.mkdir(parents=True, exist_ok=True)
    try:
        existing_mode: int | None = stat.S_IMODE(os.stat(target).st_mode)
    except FileNotFoundError:
        existing_mode = None

    fd, tmp_name = tempfile.mkstemp(
        prefix=f".{target.name}.",
        suffix=".tmp",
        dir=str(target.parent),
    )
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="") as handle:
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
        if existing_mode is not None:
            os.chmod(tmp_path, existing_mode)
        else:
            current_umask = os.umask(0)
            os.umask(current_umask)
            os.chmod(tmp_path, 0o666 & ~current_umask)
        os.replace(tmp_path, target)
    except BaseException:
        try:
            tmp_path.unlink(missing_ok=True)
        except OSError:
            pass
        raise


def _render_unified_diff(
    relpath: str,
    old_text: str,
    new_text: str,
    max_lines: int = PREVIEW_DIFF_LINES,
) -> str:
    """Render a capped unified diff between old_text and new_text."""
    old_lines = old_text.splitlines(keepends=True)
    new_lines = new_text.splitlines(keepends=True)
    diff_lines = list(
        difflib.unified_diff(
            old_lines,
            new_lines,
            fromfile=f"a/{relpath}",
            tofile=f"b/{relpath}",
        )
    )
    if not diff_lines:
        return f"{relpath}: no content changes"
    if len(diff_lines) > max_lines:
        shown = "".join(diff_lines[:max_lines])
        remaining = len(diff_lines) - max_lines
        return f"{shown}\n... [{remaining} more diff lines]"
    return "".join(diff_lines).rstrip()


class WriteFileTool(Tool):
    """Create a new file or fully replace an existing file with backup and diff preview."""

    name = "write_file"
    description = (
        "Create a new file or fully replace an existing file. "
        "Prefer edit_file for changing part of a file."
    )
    description_short = "Create or overwrite a file in the workspace."
    risk = Risk.WRITE
    path_parameters = ("path",)
    max_output_chars = 4000
    max_content_bytes = MAX_WRITE_CONTENT_BYTES
    parameters = {
        "type": "object",
        "properties": {
            "path": {
                "type": "string",
                "description": "Relative path of the file to create or overwrite.",
            },
            "content": {
                "type": "string",
                "description": "Full text content to write to the file.",
            },
        },
        "required": ["path", "content"],
    }

    def __init__(
        self,
        guard: WorkspaceGuard,
        backup_store: BackupStore | None = None,
    ) -> None:
        self.guard = guard
        self.backup_store = backup_store or BackupStore(workspace_root=guard.root)

    def preview(self, args: dict[str, Any]) -> str:
        """Render a human-readable preview: unified diff for existing files or first 40 lines."""
        path_str = str(args.get("path", ""))
        content = str(args.get("content", ""))

        try:
            target = self.guard.resolve_inside(path_str)
        except PathEscape:
            return f"write_file(path={path_str!r}) [invalid path]"

        relpath = target.relative_to(self.guard.root).as_posix()
        new_lines = content.splitlines(keepends=True)

        if target.exists() and target.is_file():
            old_text = target.read_text(encoding="utf-8", errors="replace")
            return _render_unified_diff(relpath, old_text, content)

        # New file preview: first 40 lines
        shown_lines = new_lines[:PREVIEW_NEW_FILE_LINES]
        preview_body = "".join(shown_lines).rstrip()
        if len(new_lines) > PREVIEW_NEW_FILE_LINES:
            extra = len(new_lines) - PREVIEW_NEW_FILE_LINES
            return (
                f"New file {relpath} (first {PREVIEW_NEW_FILE_LINES} lines):\n"
                f"{preview_body}\n... [{extra} more lines]"
            )
        return f"New file {relpath} ({len(new_lines)} lines):\n{preview_body}"

    def execute(self, args: dict[str, Any], context: Any = None) -> ToolResult:
        """Write content to target path after creating a pre-write backup."""
        path_str = str(args["path"])
        content = str(args["content"])

        target = self.guard.resolve_inside(path_str)
        if target.exists() and target.is_dir():
            return ToolResult(
                ok=False,
                output=f"Path is a directory, not a file: '{path_str}'",
            )

        content_bytes = len(content.encode("utf-8"))
        if content_bytes > self.max_content_bytes:
            return ToolResult(
                ok=False,
                output=(
                    f"Content too large ({content_bytes} bytes; "
                    f"max {self.max_content_bytes} bytes) for '{path_str}'"
                ),
            )

        backup_entry = self.backup_store.create_backup(target, tool_name=self.name)
        _atomic_write_text(target, content)

        relpath = target.relative_to(self.guard.root).as_posix()
        return ToolResult(
            ok=True,
            output=(
                f"Wrote {relpath} ({len(content)} chars, "
                f"backup #{backup_entry.id})."
            ),
            changed_files=[relpath],
        )


class EditFileTool(Tool):
    """Replace an exact text snippet in an existing file with backup and diff preview."""

    name = "edit_file"
    description = (
        "Replace an exact piece of text in a file with new text. "
        "old_text must match exactly once. Read the file first."
    )
    description_short = "Replace an exact text snippet in a file."
    risk = Risk.WRITE
    path_parameters = ("path",)
    max_output_chars = 4000
    parameters = {
        "type": "object",
        "properties": {
            "path": {
                "type": "string",
                "description": "Relative path of the file to edit.",
            },
            "old_text": {
                "type": "string",
                "description": "Exact existing text to replace (must match once).",
            },
            "new_text": {
                "type": "string",
                "description": "Replacement text.",
            },
        },
        "required": ["path", "old_text", "new_text"],
    }

    def __init__(
        self,
        guard: WorkspaceGuard,
        backup_store: BackupStore | None = None,
    ) -> None:
        self.guard = guard
        self.backup_store = backup_store or BackupStore(workspace_root=guard.root)

    def preview(self, args: dict[str, Any]) -> str:
        """Render a unified diff preview for the proposed exact-match edit."""
        path_str = str(args.get("path", ""))
        old_text = str(args.get("old_text", ""))
        new_text = str(args.get("new_text", ""))

        try:
            target = self.guard.resolve_inside(path_str)
        except PathEscape:
            return f"edit_file(path={path_str!r}) [invalid path]"

        relpath = target.relative_to(self.guard.root).as_posix()
        if not target.exists():
            return f"edit_file({relpath}): file not found"
        if target.is_dir():
            return f"edit_file({relpath}): path is a directory"
        if not old_text:
            return f"edit_file({relpath}): old_text is empty"

        current_text = _read_text_preserving_newlines(target)
        count = current_text.count(old_text)
        if count == 0:
            return f"edit_file({relpath}): old_text not found"
        if count > 1:
            return f"edit_file({relpath}): old_text matches {count} places (ambiguous)"

        updated_text = current_text.replace(old_text, new_text, 1)
        return _render_unified_diff(relpath, current_text, updated_text)

    def execute(self, args: dict[str, Any], context: Any = None) -> ToolResult:
        """Apply exact-match replacement after creating a pre-edit backup."""
        path_str = str(args["path"])
        old_text = str(args["old_text"])
        new_text = str(args["new_text"])

        target = self.guard.resolve_inside(path_str)
        if not target.exists():
            return ToolResult(ok=False, output=f"File not found: '{path_str}'")
        if target.is_dir():
            return ToolResult(
                ok=False,
                output=f"Path is a directory, not a file: '{path_str}'",
            )
        if not old_text:
            return ToolResult(ok=False, output="old_text must be non-empty.")

        current_text = _read_text_preserving_newlines(target)
        count = current_text.count(old_text)
        if count == 0:
            return ToolResult(
                ok=False,
                output=f"old_text not found in '{path_str}'; re-read the file.",
            )
        if count > 1:
            return ToolResult(
                ok=False,
                output=(
                    f"old_text matches {count} places in '{path_str}'; "
                    "include more surrounding lines."
                ),
            )

        backup_entry = self.backup_store.create_backup(target, tool_name=self.name)
        updated_text = current_text.replace(old_text, new_text, 1)
        _atomic_write_text(target, updated_text)

        relpath = target.relative_to(self.guard.root).as_posix()
        diff_str = _render_unified_diff(relpath, current_text, updated_text)
        return ToolResult(
            ok=True,
            output=f"Edited {relpath} (backup #{backup_entry.id}).\n{diff_str}",
            changed_files=[relpath],
        )
