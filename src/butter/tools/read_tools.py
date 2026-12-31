"""Built-in read tools: list_files, read_file, search_files.

Confined to workspace root, read-only (Risk.READ), with hard output caps
and defensive binary/missing-file handling.
"""

from __future__ import annotations

import fnmatch
import os
import re
from pathlib import Path
from typing import Any

from butter.core import Risk, ToolResult
from butter.permissions import WorkspaceGuard, is_sensitive_path
from butter.tools.base import Tool
from butter.tools.registry import ToolRegistry
from butter.tools.staleness import READ_STAMPS

IGNORED_DIRS = {
    ".git",
    "node_modules",
    "venv",
    ".venv",
    "__pycache__",
    "dist",
    "build",
    ".butter",
    ".pytest_cache",
    ".mypy_cache",
    ".ruff_cache",
}


def _resolve_tool_path(
    raw_path: str,
    guard: WorkspaceGuard | None = None,
    context: Any = None,
) -> Path:
    """Resolve a user/tool path using available guard or context."""
    if context and isinstance(context, dict):
        ctx_guard = context.get("guard")
        if isinstance(ctx_guard, WorkspaceGuard):
            return ctx_guard.resolve_inside(raw_path)
    if guard:
        return guard.resolve_inside(raw_path)
    clean = raw_path.strip().strip("'\"")
    return Path(clean).resolve() if clean else Path.cwd().resolve()


def _load_gitignore_patterns(root: Path) -> list[str]:
    gi = root / ".gitignore"
    if not gi.is_file():
        return []
    pats: list[str] = []
    try:
        for raw in gi.read_text(encoding="utf-8", errors="replace").splitlines():
            line = raw.strip()
            if not line or line.startswith("#") or line.startswith("!"):
                continue
            pats.append(line.rstrip("/"))
    except OSError:
        return []
    return pats


def _is_gitignored(rel_path: str, name: str, patterns: list[str]) -> bool:
    return any(fnmatch.fnmatch(rel_path, p) or fnmatch.fnmatch(name, p) for p in patterns)


def _is_binary_file(file_path: Path) -> bool:
    """Detect if a file appears to be binary by checking initial bytes."""
    try:
        with file_path.open("rb") as f:
            chunk = f.read(1024)
            return b"\0" in chunk
    except OSError:
        return False


class ListFilesTool(Tool):
    """Tool for listing files and directories with caps and ignore rules."""

    name = "list_files"
    description = (
        "List files and folders in a directory. Use first to explore a project. "
        "Does not read file contents."
    )
    description_short = "List files and directories in a path."
    risk = Risk.READ
    path_parameters = ("path",)
    max_output_chars = 6000
    parameters = {
        "type": "object",
        "properties": {
            "path": {
                "type": "string",
                "description": "Relative directory path to list (default '.').",
            },
            "recursive": {
                "type": "boolean",
                "description": "Whether to list subdirectories recursively (default false).",
            },
            "max_depth": {
                "type": "integer",
                "minimum": 1,
                "maximum": 4,
                "description": "Max directory depth when recursive (default 2).",
            },
        },
    }

    def __init__(
        self,
        guard: WorkspaceGuard | None = None,
        root: Path | None = None,
    ) -> None:
        super().__init__()
        self.guard = guard if guard is not None else (WorkspaceGuard(root) if root else None)

    def execute(self, args: dict[str, Any], context: Any = None) -> ToolResult:
        raw_val = args.get("path")
        if raw_val is None or (isinstance(raw_val, str) and not raw_val.strip()):
            raw_val = args.get("directory") or args.get("dir") or "."
        raw_path = str(raw_val).strip() or "."
        recursive = bool(args.get("recursive", False))
        max_depth = int(args.get("max_depth", 2))

        try:
            target_path = _resolve_tool_path(
                raw_path, guard=self.guard, context=context
            )
        except Exception as exc:
            return ToolResult(ok=False, output=f"Path resolution error: {exc}")

        if self.guard is not None:
            try:
                rel_parts = target_path.resolve().relative_to(self.guard.root).parts
                if rel_parts and rel_parts[0].lower() == ".butter":
                    return ToolResult(
                        ok=False,
                        output=f"Refused to read '{raw_path}': '.butter/' is an internal folder.",
                    )
            except ValueError:
                pass
        elif ".butter" in {p.lower() for p in target_path.parts}:
            return ToolResult(
                ok=False,
                output=f"Refused to read '{raw_path}': '.butter/' is an internal folder.",
            )

        if not target_path.exists():
            return ToolResult(ok=False, output=f"Directory not found: '{raw_path}'")

        if not target_path.is_dir():
            return ToolResult(
                ok=False,
                output=(
                    f"Path is a file, not a directory: '{raw_path}'. "
                    f"Recovery: call read_file(path='{raw_path}') instead."
                ),
            )

        entries: list[str] = []
        target_root = target_path
        gi_root = self.guard.root if self.guard is not None else target_root
        gi_pats = _load_gitignore_patterns(gi_root)

        if not recursive:
            try:
                sorted_entries = sorted(
                    target_path.iterdir(),
                    key=lambda p: (not p.is_dir(), p.name.lower()),
                )
                for entry in sorted_entries:
                    if entry.name in IGNORED_DIRS:
                        continue
                    rel_gi = (
                        entry.relative_to(gi_root).as_posix()
                        if gi_root in entry.parents or entry == gi_root
                        else entry.name
                    )
                    if _is_gitignored(rel_gi, entry.name, gi_pats):
                        continue
                    suffix = "/" if entry.is_dir() else ""
                    entries.append(f"{entry.name}{suffix}")
            except OSError as exc:
                return ToolResult(ok=False, output=f"Cannot list directory '{raw_path}': {exc}")
        else:
            try:
                for root_dir, dirs, files in os.walk(target_path):
                    # Filter ignored directories in-place to prevent traversing them
                    dirs[:] = [
                        d
                        for d in dirs
                        if d not in IGNORED_DIRS
                        and not _is_gitignored(
                            (Path(root_dir) / d).relative_to(gi_root).as_posix()
                            if gi_root in (Path(root_dir) / d).parents
                            else d,
                            d,
                            gi_pats,
                        )
                    ]

                    rel_root = Path(root_dir).relative_to(target_root)
                    current_depth = len(rel_root.parts)
                    if current_depth >= max_depth:
                        dirs.clear()

                    for d in sorted(dirs, key=str.lower):
                        entry_rel = (rel_root / d).as_posix() if str(rel_root) != "." else d
                        entries.append(f"{entry_rel}/")

                    for f in sorted(files, key=str.lower):
                        fp = Path(root_dir) / f
                        rel_gi = fp.relative_to(gi_root).as_posix() if gi_root in fp.parents else f
                        if _is_gitignored(rel_gi, f, gi_pats):
                            continue
                        entry_rel = (rel_root / f).as_posix() if str(rel_root) != "." else f
                        entries.append(entry_rel)
            except OSError as exc:
                return ToolResult(ok=False, output=f"Error walking directory '{raw_path}': {exc}")

        total_entries = len(entries)
        if total_entries == 0:
            return ToolResult(ok=True, output="(Directory is empty)")

        cap = 200
        shown_entries = entries[:cap]
        output = "\n".join(shown_entries)
        if total_entries > cap:
            output += f"\n... {total_entries - cap} more entries not shown. Narrow the path."

        return ToolResult(ok=True, output=output)


class ReadFileTool(Tool):
    """Tool for reading text file contents with line numbering and range support."""

    name = "read_file"
    description = (
        "Read a text file. Use start_line and end_line for large files. "
        "Do not use on binary files."
    )
    description_short = "Read text file contents with line numbers."
    risk = Risk.READ
    path_parameters = ("path",)
    max_output_chars = 8000
    parameters = {
        "type": "object",
        "properties": {
            "path": {"type": "string", "description": "Relative file path to read."},
            "start_line": {
                "type": "integer",
                "minimum": 1,
                "description": "1-based line number to start reading from (default 1).",
            },
            "end_line": {
                "type": "integer",
                "minimum": 1,
                "description": "1-based line number to end reading at (default start_line + 199).",
            },
        },
        "required": ["path"],
    }

    def __init__(
        self,
        guard: WorkspaceGuard | None = None,
        root: Path | None = None,
    ) -> None:
        super().__init__()
        self.guard = guard if guard is not None else (WorkspaceGuard(root) if root else None)

    def execute(self, args: dict[str, Any], context: Any = None) -> ToolResult:
        raw_path = args.get("path", "")
        if not raw_path:
            return ToolResult(ok=False, output="Missing required argument 'path'")

        try:
            target_path = _resolve_tool_path(
                raw_path, guard=self.guard, context=context
            )
        except Exception as exc:
            return ToolResult(ok=False, output=f"Path resolution error: {exc}")

        if self.guard is not None:
            try:
                rel_parts = target_path.resolve().relative_to(self.guard.root).parts
                if rel_parts and rel_parts[0].lower() == ".butter":
                    return ToolResult(
                        ok=False,
                        output=f"Refused to read '{raw_path}': '.butter/' is an internal folder.",
                    )
            except ValueError:
                pass
        elif ".butter" in {p.lower() for p in target_path.parts}:
            return ToolResult(
                ok=False,
                output=f"Refused to read '{raw_path}': '.butter/' is an internal folder.",
            )

        if not target_path.exists():
            return ToolResult(ok=False, output=f"File not found: '{raw_path}'")

        if target_path.is_dir():
            return ToolResult(
                ok=False,
                output=(
                    f"Path is a directory, not a file: '{raw_path}'. "
                    f"Recovery: call list_files(path='{raw_path}') instead."
                ),
            )

        if _is_binary_file(target_path):
            return ToolResult(
                ok=False,
                output=f"Cannot read binary file '{raw_path}'. read_file only supports text files.",
            )

        try:
            content = target_path.read_text(encoding="utf-8", errors="replace")
        except OSError as exc:
            return ToolResult(ok=False, output=f"Error reading file '{raw_path}': {exc}")

        READ_STAMPS.record(target_path)
        if not content:
            return ToolResult(ok=True, output="(File is empty)")

        lines = content.splitlines()
        total_lines = len(lines)

        start_line = int(args.get("start_line", 1))
        default_end = start_line + 199
        end_line = int(args.get("end_line", default_end))

        # Hard cap: at most 200 lines per call
        if end_line > start_line + 199:
            end_line = start_line + 199

        start_idx = max(0, start_line - 1)
        end_idx = min(total_lines, end_line)

        selected_lines = lines[start_idx:end_idx]
        formatted = [
            f"{start_idx + i + 1:4d}| {line}"
            for i, line in enumerate(selected_lines)
        ]
        output = "\n".join(formatted)

        if end_idx < total_lines:
            output += (
                f"\nShowing lines {start_line}-{end_idx} of {total_lines}. "
                f"Call again with start_line={end_idx + 1} to continue."
            )

        return ToolResult(ok=True, output=output)


class SearchFilesTool(Tool):
    """Tool for searching file contents by pattern or regex across workspace files."""

    name = "search_files"
    description = (
        "Search file contents for a text or regex pattern. Returns file, line number, "
        "and the matching line. Use to find where something is defined or used."
    )
    description_short = "Search file contents for text or regex pattern."
    risk = Risk.READ
    path_parameters = ("path",)
    max_output_chars = 6000
    parameters = {
        "type": "object",
        "properties": {
            "pattern": {"type": "string", "description": "Search pattern or regular expression."},
            "path": {
                "type": "string",
                "description": "Starting directory path to search (default '.').",
            },
            "glob": {
                "type": "string",
                "description": "Optional file glob filter (e.g. '*.py').",
            },
            "regex": {
                "type": "boolean",
                "description": "Treat pattern as regular expression (default false).",
            },
            "case_sensitive": {
                "type": "boolean",
                "description": "Perform case-sensitive matching (default false).",
            },
        },
        "required": ["pattern"],
    }

    def __init__(
        self,
        guard: WorkspaceGuard | None = None,
        root: Path | None = None,
    ) -> None:
        super().__init__()
        self.guard = guard if guard is not None else (WorkspaceGuard(root) if root else None)

    def execute(self, args: dict[str, Any], context: Any = None) -> ToolResult:
        pattern = args.get("pattern", "")
        if not pattern:
            return ToolResult(ok=False, output="Missing required argument 'pattern'")

        raw_path = args.get("path", ".")
        glob_filter = args.get("glob")
        is_regex = bool(args.get("regex", False))
        case_sensitive = bool(args.get("case_sensitive", False))

        try:
            target_path = _resolve_tool_path(
                raw_path, guard=self.guard, context=context
            )
        except Exception as exc:
            return ToolResult(ok=False, output=f"Path resolution error: {exc}")

        if self.guard is not None:
            try:
                rel_parts = target_path.resolve().relative_to(self.guard.root).parts
                if rel_parts and rel_parts[0].lower() == ".butter":
                    return ToolResult(
                        ok=False,
                        output=f"Refused to read '{raw_path}': '.butter/' is an internal folder.",
                    )
            except ValueError:
                pass
        elif ".butter" in {p.lower() for p in target_path.parts}:
            return ToolResult(
                ok=False,
                output=f"Refused to read '{raw_path}': '.butter/' is an internal folder.",
            )

        if not target_path.exists():
            return ToolResult(ok=False, output=f"Search path not found: '{raw_path}'")

        # Compile search regex
        flags = 0 if case_sensitive else re.IGNORECASE
        if is_regex:
            try:
                compiled_pattern = re.compile(pattern, flags=flags)
            except re.error as exc:
                return ToolResult(
                    ok=False,
                    output=f"Invalid regular expression '{pattern}': {exc}",
                )
        else:
            if "*" in pattern or "?" in pattern:
                wildcard_re = re.escape(pattern).replace(r"\*", ".*").replace(r"\?", ".")
                compiled_pattern = re.compile(wildcard_re, flags=flags)
            else:
                compiled_pattern = re.compile(re.escape(pattern), flags=flags)

        matches: list[str] = []
        files_to_search: list[Path] = []

        if target_path.is_file():
            files_to_search.append(target_path)
            search_root = target_path.parent
        else:
            search_root = target_path
            gi_root = self.guard.root if self.guard is not None else search_root
            gi_pats = _load_gitignore_patterns(gi_root)
            for root_dir, dirs, files in os.walk(target_path):
                dirs[:] = [
                    d
                    for d in dirs
                    if d not in IGNORED_DIRS
                    and not _is_gitignored(
                        (Path(root_dir) / d).relative_to(gi_root).as_posix()
                        if gi_root in (Path(root_dir) / d).parents
                        else d,
                        d,
                        gi_pats,
                    )
                ]
                for f in files:
                    if glob_filter and not fnmatch.fnmatch(f, glob_filter):
                        continue
                    file_path = Path(root_dir) / f
                    rel_for_check = file_path.relative_to(search_root).as_posix()
                    rel_gi = (
                        file_path.relative_to(gi_root).as_posix()
                        if gi_root in file_path.parents
                        else f
                    )
                    if is_sensitive_path(rel_for_check) or _is_gitignored(rel_gi, f, gi_pats):
                        continue
                    files_to_search.append(file_path)

        match_cap = 40
        total_matches = 0

        for file_path in files_to_search:
            if _is_binary_file(file_path):
                continue
            try:
                text = file_path.read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue

            rel_display = file_path.relative_to(search_root).as_posix()
            for line_no, line in enumerate(text.splitlines(), start=1):
                if compiled_pattern.search(line):
                    total_matches += 1
                    if len(matches) < match_cap:
                        trimmed_line = line.strip()[:160]
                        matches.append(f"{rel_display}:{line_no}: {trimmed_line}")

        if total_matches == 0:
            return ToolResult(ok=True, output=f"No matches found for pattern '{pattern}'.")

        output = "\n".join(matches)
        if total_matches > match_cap:
            output += f"\n... and {total_matches - match_cap} more matches not shown."

        return ToolResult(ok=True, output=output)


def create_default_registry(
    guard: WorkspaceGuard | None = None,
    root: Path | None = None,
) -> ToolRegistry:
    """Create and populate a ToolRegistry with default built-in tools.

    Registers:
    - list_files
    - read_file
    - search_files
    """
    registry = ToolRegistry()
    registry.register(ListFilesTool(guard=guard, root=root))
    registry.register(ReadFileTool(guard=guard, root=root))
    registry.register(SearchFilesTool(guard=guard, root=root))
    return registry
