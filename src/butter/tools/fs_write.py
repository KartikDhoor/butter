"""File-writing tool with unified diff preview and pre-write backup integration.

Per Part 2 Section 6.2 (T4: write_file) & Part 3 Section 8.5:
- Declares Risk.WRITE, full and short descriptions, explicit path_parameters
- Previews new files (first 40 lines) and existing files (unified diff)
- Enforces 200 KB content cap and creates a BackupStore entry before writing
- Creates parent directories when needed and handles errors as ok=False ToolResults.
"""

from __future__ import annotations

import difflib
from typing import Any

from butter.core import Risk, ToolResult
from butter.permissions.guard import PathEscape, WorkspaceGuard
from butter.tools.backups import BackupStore
from butter.tools.base import Tool

MAX_WRITE_CONTENT_BYTES = 200 * 1024  # 200 KB per Part 2 Section 6.2
PREVIEW_NEW_FILE_LINES = 40
PREVIEW_DIFF_LINES = 60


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
            old_lines = old_text.splitlines(keepends=True)
            diff_lines = list(
                difflib.unified_diff(
                    old_lines,
                    new_lines,
                    fromfile=f"a/{relpath}",
                    tofile=f"b/{relpath}",
                )
            )
            if not diff_lines:
                return f"write_file({relpath}): no content changes"
            if len(diff_lines) > PREVIEW_DIFF_LINES:
                shown = "".join(diff_lines[:PREVIEW_DIFF_LINES])
                remaining = len(diff_lines) - PREVIEW_DIFF_LINES
                return f"{shown}\n... [{remaining} more diff lines]"
            return "".join(diff_lines).rstrip()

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
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")

        relpath = target.relative_to(self.guard.root).as_posix()
        return ToolResult(
            ok=True,
            output=(
                f"Wrote {relpath} ({len(content)} chars, "
                f"backup #{backup_entry.id})."
            ),
            changed_files=[relpath],
        )
