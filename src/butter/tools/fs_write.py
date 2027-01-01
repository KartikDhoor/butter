"""File-writing tool with unified diff preview and pre-write backup integration.

Per Part 2 Section 6.2 (T4: write_file) & Part 3 Section 8.5:
- Declares Risk.WRITE, full and short descriptions, explicit path_parameters
- Previews new files (first 40 lines) and existing files (unified diff)
- Enforces 200 KB content cap and creates a BackupStore entry before writing
- Creates parent directories when needed and handles errors as ok=False ToolResults.
"""

from __future__ import annotations

import ast
import difflib
import errno
import json
import os
import stat
import tempfile
import tomllib
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

from butter.core import Risk, ToolResult
from butter.permissions.guard import PathEscape, WorkspaceGuard
from butter.tools.backups import BackupEntry, BackupStore
from butter.tools.base import Tool
from butter.tools.staleness import READ_STAMPS

MAX_WRITE_CONTENT_BYTES = 200 * 1024  # 200 KB per Part 2 Section 6.2
PREVIEW_NEW_FILE_LINES = 40
PREVIEW_DIFF_LINES = 60
DEFAULT_FUZZY_THRESHOLD = 0.90
NEAREST_REGION_MAX_LINES = 30
FUZZY_NOTE = "fuzzy match applied ({percent}% similar) - verify the diff"
SYNTAX_CHECK_SUFFIXES = {".py", ".json", ".toml"}
_WIN_RESERVED_NAMES = frozenset(
    {"CON", "PRN", "AUX", "NUL"}
    | {f"COM{i}" for i in range(1, 10)}
    | {f"LPT{i}" for i in range(1, 10)}
)


def _is_windows_reserved_name(target: Path) -> bool:
    """Return True when target's filename stem is a Windows reserved device name."""
    stem = target.name.split(".", 1)[0].upper()
    return stem in _WIN_RESERVED_NAMES


def _is_protected_internal_dir(target: Path, root: Path) -> bool:
    """Return True when target is inside .git/ or .butter/ under workspace root."""
    try:
        parts = target.relative_to(root).parts
    except ValueError:
        return False
    return bool(parts) and parts[0].lower() in (".git", ".butter")


def _format_write_os_error(relpath: str, exc: OSError) -> str:
    """Map write-path OSErrors to a short, plain user-facing message."""
    err_no = getattr(exc, "errno", None)
    win_err = getattr(exc, "winerror", None)
    if isinstance(exc, PermissionError) or err_no in (errno.EACCES, errno.EPERM, errno.EROFS):
        return f"Cannot write '{relpath}': permission denied, read-only, or file is locked."
    if err_no == errno.ENOSPC or win_err in (39, 112):
        return f"Cannot write '{relpath}': disk is full."
    if err_no == errno.ENAMETOOLONG or win_err == 206:
        return f"Cannot write '{relpath}': path is too long."
    if err_no in (errno.EINVAL, errno.ENOENT) or win_err in (123, 267):
        return f"Cannot write '{relpath}': invalid file name."
    return f"Cannot write '{relpath}': {exc}"


@dataclass(frozen=True)
class EditResolution:
    """Outcome of the three-stage edit matcher."""

    updated_text: str | None = None
    stage: str | None = None  # "exact", "trimmed", or "fuzzy"
    similarity: float | None = None
    not_found: bool = False
    ambiguous_count: int = 0
    nearest_region: str = ""


@dataclass(frozen=True)
class SyntaxIssue:
    """One syntax problem found after a write (Session 7.8)."""

    message: str
    line: int | None = None
    column: int | None = None
    text: str = ""


def _line_at(content: str, line: int | None) -> str:
    """Return the 1-based line text, or an empty string."""
    if not line or line < 1:
        return ""
    lines = content.splitlines()
    if line > len(lines):
        return ""
    return lines[line - 1]


def _toml_position(message: str) -> tuple[int | None, int | None]:
    """Read `line N column M` out of a TOML error message."""
    marker = "(at line "
    index = message.find(marker)
    if index < 0:
        return None, None
    tail = message[index + len(marker) :]
    digits = ""
    for char in tail:
        if char.isdigit():
            digits += char
        else:
            break
    line = int(digits) if digits else None
    column = None
    col_marker = "column "
    col_index = tail.find(col_marker)
    if col_index >= 0:
        col_digits = ""
        for char in tail[col_index + len(col_marker) :]:
            if char.isdigit():
                col_digits += char
            else:
                break
        column = int(col_digits) if col_digits else None
    return line, column


def check_syntax(target: Path, content: str) -> SyntaxIssue | None:
    """Return a syntax issue for `.py`, `.json`, or `.toml`; None otherwise."""
    suffix = target.suffix.lower()
    if suffix == ".py":
        try:
            ast.parse(content, filename=str(target))
        except SyntaxError as exc:
            line = exc.lineno
            return SyntaxIssue(
                message=exc.msg or "invalid syntax",
                line=line,
                column=exc.offset,
                text=_line_at(content, line),
            )
        return None
    if suffix == ".json":
        try:
            json.loads(content)
        except json.JSONDecodeError as exc:
            return SyntaxIssue(
                message=exc.msg,
                line=exc.lineno,
                column=exc.colno,
                text=_line_at(content, exc.lineno),
            )
        return None
    if suffix == ".toml":
        try:
            tomllib.loads(content)
        except tomllib.TOMLDecodeError as exc:
            raw = str(exc)
            line, column = _toml_position(raw)
            return SyntaxIssue(
                message=raw.split(" (at line")[0],
                line=line,
                column=column,
                text=_line_at(content, line),
            )
        return None
    return None


def _syntax_failure_output(
    relpath: str, issue: SyntaxIssue, entry: BackupEntry | None = None
) -> str:
    """Build the ok=False output for a write that was aborted or rolled back."""
    location = "line ?"
    if issue.line is not None:
        location = f"line {issue.line}"
        if issue.column is not None:
            location += f", column {issue.column}"
    parts = [f"Syntax error in '{relpath}' at {location}: {issue.message}"]
    if issue.text:
        parts.append(f"{issue.line:>4} | {issue.text}")
    if entry is not None:
        parts.append(
            f"write rolled back; backup #{entry.id} removed and the file is unchanged."
        )
    else:
        parts.append("write aborted; the file is unchanged.")
    return "\n".join(parts)


def _mtime_label(target: Path) -> str:
    """Return the on-disk modification time as `YYYY-MM-DD HH:MM:SS`."""
    try:
        mtime = target.stat().st_mtime
    except OSError:
        return "unknown"
    return datetime.fromtimestamp(mtime).strftime("%Y-%m-%d %H:%M:%S")

def _read_text_strict(target: Path) -> tuple[str | None, bool, str | None]:
    """Read UTF-8 text strictly without replacing invalid bytes.

    Returns (text, had_utf8_bom, error_message).
    """
    raw = target.read_bytes()
    if raw.startswith((b"\xff\xfe", b"\xfe\xff")) or b"\x00" in raw:
        return None, False, "file is not UTF-8 text; not edited"
    had_bom = raw.startswith(b"\xef\xbb\xbf")
    payload = raw[3:] if had_bom else raw
    try:
        text = payload.decode("utf-8")
    except UnicodeDecodeError:
        return None, False, "file is not UTF-8 text; not edited"
    return text, had_bom, None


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
    norm_lines: list[str] = []
    for dl in diff_lines:
        if dl.endswith("\n"):
            norm_lines.append(dl)
        else:
            norm_lines.append(dl + "\n")
            norm_lines.append("\\ No newline at end of file\n")
    diff_lines = norm_lines
    if len(diff_lines) > max_lines:
        shown = "".join(diff_lines[:max_lines])
        remaining = len(diff_lines) - max_lines
        return f"{shown}\n... [{remaining} more diff lines]"
    return "".join(diff_lines).rstrip()


def _split_lines_keepends(text: str) -> list[str]:
    """Split text into lines while keeping each line ending."""
    return text.splitlines(keepends=True)


def _line_ending(line: str) -> str:
    """Return the line ending of one line, or an empty string."""
    if line.endswith("\r\n"):
        return "\r\n"
    if line.endswith("\n"):
        return "\n"
    if line.endswith("\r"):
        return "\r"
    return ""


def _line_body(line: str) -> str:
    """Return one line without its line ending."""
    ending = _line_ending(line)
    return line[: len(line) - len(ending)] if ending else line


def _normalized_lines(lines: list[str]) -> list[str]:
    """Return lines with endings and leading/trailing whitespace removed."""
    return [_line_body(line).strip() for line in lines]


def _detect_newline(text: str) -> str:
    """Pick CRLF or LF from the dominant newline style in text."""
    crlf_count = text.count("\r\n")
    lf_count = text.count("\n") - crlf_count
    return "\r\n" if crlf_count > lf_count else "\n"


def _leading_whitespace(body: str) -> str:
    """Return the leading spaces and tabs of one line body."""
    stripped = body.lstrip(" \t")
    return body[: len(body) - len(stripped)]


def _first_nonblank_indent(lines: list[str]) -> str:
    """Return the leading whitespace of the first non-blank line."""
    for line in lines:
        body = _line_body(line)
        if body.strip():
            return _leading_whitespace(body)
    return ""


def _reindent_line(body: str, old_indent: str, file_indent: str) -> str:
    """Shift one new_text line from old_text's base indent to the file's indent.

    Lines that start with old_text's base indentation swap that prefix for the
    file region's base indentation. Blank lines and lines at a shallower indent
    than old_text's base are left unchanged.
    """
    if not body.strip():
        return body
    lead = _leading_whitespace(body)
    rest = body[len(lead) :]
    if lead.startswith(old_indent):
        return file_indent + lead[len(old_indent) :] + rest
    return body


def _build_replacement(
    old_lines: list[str],
    region_lines: list[str],
    new_text: str,
    newline: str,
) -> str:
    """Build the replacement text with the file's indentation and newlines.

    A line whose old_text body matches the file body after trimming keeps the
    file's own leading whitespace (tabs stay tabs). Other lines shift from
    old_text's base indent to the region's base indent.
    """
    old_indent = _first_nonblank_indent(old_lines)
    file_indent = _first_nonblank_indent(region_lines)
    old_bodies = [_line_body(line) for line in old_lines]
    region_bodies = [_line_body(line) for line in region_lines]
    new_lines = _split_lines_keepends(new_text)
    if not new_lines:
        return ""
    region_ends_with_newline = bool(region_lines) and bool(_line_ending(region_lines[-1]))
    parts: list[str] = []
    last_index = len(new_lines) - 1
    for index, raw_line in enumerate(new_lines):
        body = _line_body(raw_line)
        if index < len(old_bodies) and index < len(region_bodies):
            old_lead = _leading_whitespace(old_bodies[index])
            file_lead = _leading_whitespace(region_bodies[index])
            same_body = old_bodies[index].strip() == region_bodies[index].strip()
            if same_body and old_lead != file_lead and body.strip():
                body = file_lead + body.lstrip(" \t")
            else:
                body = _reindent_line(body, old_indent, file_indent)
        else:
            body = _reindent_line(body, old_indent, file_indent)
        ending = "" if (index == last_index and not region_ends_with_newline) else newline
        parts.append(body + ending)
    return "".join(parts)


def _line_offsets(lines: list[str]) -> list[int]:
    """Return the character offset where each line starts, plus the end."""
    offsets = [0]
    for line in lines:
        offsets.append(offsets[-1] + len(line))
    return offsets


def _replace_line_region(
    current_text: str,
    file_lines: list[str],
    start_line: int,
    end_line: int,
    replacement: str,
) -> str:
    """Replace the inclusive line range in current_text with replacement."""
    offsets = _line_offsets(file_lines)
    return (
        current_text[: offsets[start_line]]
        + replacement
        + current_text[offsets[end_line + 1] :]
    )


def _find_trimmed_regions(
    file_lines: list[str], old_norm: list[str]
) -> list[tuple[int, int]]:
    """Find file line ranges whose non-blank trimmed lines match old_text."""
    old_keys = [key for key in old_norm if key]
    if not old_keys:
        return []
    file_entries = [
        (index, key)
        for index, key in enumerate(_normalized_lines(file_lines))
        if key
    ]
    width = len(old_keys)
    regions: list[tuple[int, int]] = []
    for pos in range(len(file_entries) - width + 1):
        window = file_entries[pos : pos + width]
        if [key for _, key in window] != old_keys:
            continue
        regions.append((window[0][0], window[-1][0]))
    return regions


def _stage3_candidate_lines(
    file_lines: list[str], old_norm: list[str]
) -> list[tuple[int, int]]:
    """Find regions bounded by old_text's first and last non-blank lines."""
    nonblank_positions = [index for index, key in enumerate(old_norm) if key]
    if not nonblank_positions:
        return []
    first_key = old_norm[nonblank_positions[0]]
    last_key = old_norm[nonblank_positions[-1]]
    single_line = nonblank_positions[0] == nonblank_positions[-1]
    file_norm = _normalized_lines(file_lines)
    starts = [index for index, key in enumerate(file_norm) if key == first_key]
    ends = [index for index, key in enumerate(file_norm) if key == last_key]
    candidates: list[tuple[int, int]] = []
    for start in starts:
        if single_line:
            if start in ends:
                candidates.append((start, start))
            continue
        for end in ends:
            if end > start:
                candidates.append((start, end))
    return candidates


def _string_ratio(left: str, right: str) -> float:
    """Return a deterministic difflib similarity ratio between two strings."""
    if not left and not right:
        return 1.0
    return difflib.SequenceMatcher(None, left, right, autojunk=False).ratio()


def _region_ratio(old_join: str, region_lines: list[str]) -> float:
    """Compare trimmed old_text lines with trimmed candidate file lines."""
    region_join = "\n".join(_normalized_lines(region_lines))
    return _string_ratio(old_join, region_join)


def _format_nearest_region(
    file_lines: list[str], start_line: int, end_line: int, similarity: float
) -> str:
    """Format the nearest file region with line numbers (capped at 30 lines)."""
    capped_end = min(end_line, start_line + NEAREST_REGION_MAX_LINES - 1)
    header = (
        f"nearest region ({round(similarity * 100)}% similar, "
        f"lines {start_line + 1}-{end_line + 1}):"
    )
    out = [header]
    for index in range(start_line, capped_end + 1):
        out.append(f"{index + 1:>4} | {_line_body(file_lines[index])}")
    if capped_end < end_line:
        hidden = end_line - capped_end
        suffix = "line" if hidden == 1 else "lines"
        out.append(f"     | ... [{hidden} more {suffix}]")
    return "\n".join(out)


def _nearest_region(
    file_lines: list[str],
    old_norm: list[str],
    best_candidate: tuple[int, int] | None,
    best_ratio: float,
) -> str:
    """Return the nearest file region when no edit match is accepted."""
    if not file_lines:
        return ""
    old_join = "\n".join(old_norm)
    if best_candidate is None:
        window = max(1, len(old_norm))
        for start in range(len(file_lines)):
            end = min(start + window - 1, len(file_lines) - 1)
            ratio = _region_ratio(old_join, file_lines[start : end + 1])
            if ratio > best_ratio:
                best_ratio = ratio
                best_candidate = (start, end)
    if best_candidate is None:
        return ""
    start, end = best_candidate
    return _format_nearest_region(file_lines, start, end, best_ratio)


def resolve_edit_text(
    current_text: str,
    old_text: str,
    new_text: str,
    fuzzy_threshold: float = DEFAULT_FUZZY_THRESHOLD,
) -> EditResolution:
    """Resolve an edit with the three-stage matcher (exact, trimmed, fuzzy)."""
    count = current_text.count(old_text)
    if count == 1:
        return EditResolution(
            updated_text=current_text.replace(old_text, new_text, 1),
            stage="exact",
        )
    if count > 1:
        return EditResolution(ambiguous_count=count)

    file_lines = _split_lines_keepends(current_text)
    old_lines = _split_lines_keepends(old_text)
    old_norm = _normalized_lines(old_lines)
    old_join = "\n".join(old_norm)

    trimmed_regions = _find_trimmed_regions(file_lines, old_norm)
    if len(trimmed_regions) > 1:
        return EditResolution(ambiguous_count=len(trimmed_regions))
    if len(trimmed_regions) == 1:
        start_line, end_line = trimmed_regions[0]
        region_lines = file_lines[start_line : end_line + 1]
        newline = _line_ending(region_lines[0]) or _detect_newline(current_text)
        replacement = _build_replacement(old_lines, region_lines, new_text, newline)
        updated = _replace_line_region(
            current_text, file_lines, start_line, end_line, replacement
        )
        return EditResolution(updated_text=updated, stage="trimmed", similarity=1.0)

    if fuzzy_threshold < 1.0:
        candidates = _stage3_candidate_lines(file_lines, old_norm)
        accepted: list[tuple[int, int, float]] = []
        best_candidate: tuple[int, int] | None = None
        best_ratio = -1.0
        for start_line, end_line in candidates:
            ratio = _region_ratio(old_join, file_lines[start_line : end_line + 1])
            if ratio > best_ratio:
                best_ratio = ratio
                best_candidate = (start_line, end_line)
            if ratio >= fuzzy_threshold:
                accepted.append((start_line, end_line, ratio))
        if len(accepted) > 1:
            return EditResolution(ambiguous_count=len(accepted))
        if len(accepted) == 1:
            start_line, end_line, ratio = accepted[0]
            region_lines = file_lines[start_line : end_line + 1]
            newline = _line_ending(region_lines[0]) or _detect_newline(current_text)
            replacement = _build_replacement(old_lines, region_lines, new_text, newline)
            updated = _replace_line_region(
                current_text, file_lines, start_line, end_line, replacement
            )
            return EditResolution(updated_text=updated, stage="fuzzy", similarity=ratio)
        nearest = _nearest_region(file_lines, old_norm, best_candidate, best_ratio)
        return EditResolution(not_found=True, nearest_region=nearest)

    nearest = _nearest_region(file_lines, old_norm, None, -1.0)
    return EditResolution(not_found=True, nearest_region=nearest)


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
            diff = _render_unified_diff(relpath, old_text, content)
            return f"On disk: modified {_mtime_label(target)}\n{diff}"

        # New file preview: first 40 lines
        READ_STAMPS.mark_absent(target)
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
        if _is_protected_internal_dir(target, self.guard.root):
            rel = target.relative_to(self.guard.root).as_posix()
            return ToolResult(
                ok=False,
                output=f"Refused to write '{rel}': '.git/' and '.butter/' are protected folders.",
            )
        if target.exists() and target.is_dir():
            return ToolResult(
                ok=False,
                output=f"Path is a directory, not a file: '{path_str}'",
            )
        _extensionless_files = {
            "makefile",
            "dockerfile",
            "readme",
            "license",
            "procfile",
            "vagrantfile",
            "gemfile",
            "rakefile",
        }
        if (
            not target.exists()
            and content == ""
            and not target.suffix
            and not target.name.startswith(".")
            and target.name.lower() not in _extensionless_files
        ):
            return ToolResult(
                ok=False,
                output=(
                    f"Cannot create a directory with write_file ('{path_str}' has no "
                    "extension and empty content). To create a directory, use "
                    f"run_command with 'mkdir {path_str}' instead."
                ),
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

        relpath = target.relative_to(self.guard.root).as_posix()
        if _is_windows_reserved_name(target):
            return ToolResult(
                ok=False,
                output=f"Cannot write '{relpath}': invalid file name (reserved device name).",
            )
        if target.exists() and READ_STAMPS.was_absent(target):
            READ_STAMPS.forget(target)
            return ToolResult(
                ok=False,
                output=(
                    f"Refused to write '{relpath}': the file appeared on disk since "
                    "this task started (would clobber a manual change). Call read_file first."
                ),
            )
        existing_raw: bytes | None = None
        had_bom = False
        if target.exists() and target.is_file():
            try:
                existing_raw = target.read_bytes()
            except OSError:
                existing_raw = None
            if existing_raw is not None and b"\x00" in existing_raw:
                return ToolResult(
                    ok=False,
                    output=f"Refused to overwrite '{relpath}': file contains binary NUL bytes.",
                )
            had_bom = bool(existing_raw and existing_raw.startswith(b"\xef\xbb\xbf"))
            if existing_raw is not None and "\r\n" not in content:
                existing_text = (
                    existing_raw[3:] if had_bom else existing_raw
                ).decode("utf-8", errors="replace")
                if _detect_newline(existing_text) == "\r\n":
                    content = content.replace("\n", "\r\n")
            stale = READ_STAMPS.stale_message(target)
            if stale:
                READ_STAMPS.forget(target)
                return ToolResult(ok=False, output=f"Refused to write '{relpath}': {stale}")

        issue = check_syntax(target, content)
        if issue is not None:
            return ToolResult(ok=False, output=_syntax_failure_output(relpath, issue))

        add_bom = had_bom and not content.startswith("\ufeff")
        final_content = ("\ufeff" + content) if add_bom else content

        if existing_raw is not None and final_content.encode("utf-8") == existing_raw:
            return ToolResult(
                ok=True,
                output=(
                    "No changes: file already has this content. "
                    "Do not write it again; go to the next step."
                ),
                changed_files=[],
            )

        backup_entry: BackupEntry | None = None
        try:
            backup_entry = self.backup_store.create_backup(
                target,
                tool_name=self.name,
                task_id=self.backup_store.current_task_id(),
            )
            _atomic_write_text(target, final_content)
        except OSError as exc:
            READ_STAMPS.forget(target)
            return ToolResult(ok=False, output=_format_write_os_error(relpath, exc))

        self.backup_store.record_write(backup_entry, target)
        READ_STAMPS.record_content(target, final_content)
        short_note = ""
        if existing_raw is not None:
            old_line_count = len(existing_raw.splitlines())
            new_line_count = len(final_content.splitlines())
            if old_line_count >= 10 and new_line_count < (old_line_count / 2):
                short_note = f" (replaced {old_line_count} lines with {new_line_count})"
        return ToolResult(
            ok=True,
            output=(
                f"Wrote {relpath} ({len(content)} chars, "
                f"backup #{backup_entry.id}).{short_note}"
            ),
            changed_files=[relpath],
        )


def _apply_insert_line(
    current_text: str, insert_line: Any, new_text: str
) -> tuple[str | None, str | None]:
    """Insert ``new_text`` before 1-indexed ``insert_line`` (or append at len+1)."""
    if isinstance(insert_line, bool) or not isinstance(insert_line, int):
        return None, "insert_line must be an integer."
    lines = current_text.splitlines(keepends=True)
    max_line = len(lines) + 1
    if insert_line < 1 or insert_line > max_line:
        return None, f"insert_line {insert_line} out of range (1..{max_line})."
    inserted = new_text
    if inserted and not inserted.endswith(("\n", "\r")):
        inserted += "\n"
    idx = insert_line - 1
    if idx == len(lines) and lines and not lines[-1].endswith(("\n", "\r")):
        lines[-1] = lines[-1] + "\n"
    updated_lines = [*lines[:idx], inserted, *lines[idx:]]
    return "".join(updated_lines), None


class EditFileTool(Tool):
    """Replace an exact text snippet in an existing file with backup and diff preview."""

    name = "edit_file"
    description = (
        "Replace a piece of text in a file with new text. "
        "old_text must match once; small whitespace differences are tolerated. "
        "Read the file first."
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
            "insert_line": {
                "type": "integer",
                "description": (
                    "Optional 1-indexed line number to insert new_text before "
                    "(use 1 for top of file) when old_text is empty."
                ),
            },
        },
        "required": ["path", "old_text", "new_text"],
    }

    def __init__(
        self,
        guard: WorkspaceGuard,
        backup_store: BackupStore | None = None,
        fuzzy_threshold: float = DEFAULT_FUZZY_THRESHOLD,
    ) -> None:
        self.guard = guard
        self.backup_store = backup_store or BackupStore(workspace_root=guard.root)
        self.fuzzy_threshold = fuzzy_threshold

    def _preview_with_target(
        self, target: Path, relpath: str, old_text: str, new_text: str
    ) -> str:
        current_text = _read_text_preserving_newlines(target)
        resolution = resolve_edit_text(
            current_text, old_text, new_text, self.fuzzy_threshold
        )
        if resolution.not_found:
            message = f"edit_file({relpath}): old_text not found"
            if resolution.nearest_region:
                message += f"\n{resolution.nearest_region}"
            return message
        if resolution.ambiguous_count:
            return (
                f"edit_file({relpath}): old_text matches "
                f"{resolution.ambiguous_count} places (ambiguous)"
            )
        assert resolution.updated_text is not None
        return _render_unified_diff(relpath, current_text, resolution.updated_text)

    def preview(self, args: dict[str, Any]) -> str:
        """Render a unified diff preview from the resolved file region."""
        path_str = str(args.get("path", ""))
        old_text = str(args.get("old_text", ""))
        new_text = str(args.get("new_text", ""))
        insert_line = args.get("insert_line")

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
            current_text = _read_text_preserving_newlines(target)
            if insert_line is None:
                if not new_text:
                    return f"edit_file({relpath}): old_text and new_text are both empty"
                if not current_text.strip():
                    updated = new_text
                else:
                    sep = "" if current_text.endswith("\n") else "\n"
                    updated = current_text + sep + new_text
            else:
                updated_opt, err = _apply_insert_line(current_text, insert_line, new_text)
                if err is not None or updated_opt is None:
                    return f"edit_file({relpath}): {err}"
                updated = updated_opt
            body = _render_unified_diff(relpath, current_text, updated)
            return f"On disk: modified {_mtime_label(target)}\n{body}"
        body = self._preview_with_target(target, relpath, old_text, new_text)
        return f"On disk: modified {_mtime_label(target)}\n{body}"

    def execute(self, args: dict[str, Any], context: Any = None) -> ToolResult:
        """Apply the resolved edit after creating a pre-edit backup."""
        path_str = str(args["path"])
        old_text = str(args["old_text"])
        new_text = str(args["new_text"])
        insert_line = args.get("insert_line")

        target = self.guard.resolve_inside(path_str)
        if _is_protected_internal_dir(target, self.guard.root):
            rel = target.relative_to(self.guard.root).as_posix()
            return ToolResult(
                ok=False,
                output=f"Refused to edit '{rel}': '.git/' and '.butter/' are protected folders.",
            )
        if not target.exists():
            return ToolResult(ok=False, output=f"File not found: '{path_str}'")
        if target.is_dir():
            return ToolResult(
                ok=False,
                output=f"Path is a directory, not a file: '{path_str}'",
            )
        if not old_text and insert_line is None and not new_text:
            return ToolResult(
                ok=False,
                output=(
                    "old_text and new_text cannot both be empty "
                    "(or pass insert_line=1 to insert at the top)."
                ),
            )

        stale = READ_STAMPS.stale_message(target)
        if stale:
            READ_STAMPS.forget(target)
            return ToolResult(ok=False, output=f"Refused to edit '{path_str}': {stale}")

        current_text, had_bom, enc_err = _read_text_strict(target)
        if enc_err is not None or current_text is None:
            return ToolResult(ok=False, output=enc_err or "file is not UTF-8 text; not edited")
        updated_text: str
        resolution: EditResolution | None = None
        if not old_text and insert_line is not None:
            inserted_text, insert_err = _apply_insert_line(current_text, insert_line, new_text)
            if insert_err is not None or inserted_text is None:
                return ToolResult(ok=False, output=insert_err or "Invalid insert_line.")
            updated_text = inserted_text
        elif not old_text:
            new_lf = new_text.replace("\r\n", "\n").strip()
            cur_lf = current_text.replace("\r\n", "\n")
            non_blank_new = [ln.strip() for ln in new_lf.splitlines() if ln.strip()]
            cur_norm = "\n".join(ln.strip() for ln in cur_lf.splitlines() if ln.strip())
            head3 = "\n".join(non_blank_new[:3])
            is_dup = (bool(new_lf) and new_lf in cur_lf) or (
                len(non_blank_new) >= 3 and head3 in cur_norm
            )
            if is_dup:
                return ToolResult(
                    ok=False,
                    output=(
                        "This text is already in the file; use write_file to replace "
                        "the whole file or edit_file with old_text"
                    ),
                )
            if not current_text.strip():
                updated_text = new_text
            else:
                sep = "" if current_text.endswith("\n") else "\n"
                updated_text = current_text + sep + new_text
        else:
            resolution = resolve_edit_text(
                current_text, old_text, new_text, self.fuzzy_threshold
            )
            if resolution.not_found:
                output = f"old_text not found in '{path_str}'; re-read the file."
                if resolution.nearest_region:
                    output += f"\n{resolution.nearest_region}"
                return ToolResult(ok=False, output=output)
            if resolution.ambiguous_count:
                return ToolResult(
                    ok=False,
                    output=(
                        f"old_text matches {resolution.ambiguous_count} places in "
                        f"'{path_str}'; include more surrounding lines."
                    ),
                )
            assert resolution.updated_text is not None
            updated_text = resolution.updated_text

        relpath = target.relative_to(self.guard.root).as_posix()
        if _is_windows_reserved_name(target):
            return ToolResult(
                ok=False,
                output=f"Cannot write '{relpath}': invalid file name (reserved device name).",
            )
        if updated_text == current_text:
            return ToolResult(
                ok=True,
                output=(
                    "No changes: file already has this content. "
                    "Do not write it again; go to the next step."
                ),
                changed_files=[],
            )
        issue = check_syntax(target, updated_text)
        if issue is not None:
            return ToolResult(ok=False, output=_syntax_failure_output(relpath, issue))

        final_updated = ("\ufeff" + updated_text) if had_bom else updated_text
        backup_entry: BackupEntry | None = None
        try:
            backup_entry = self.backup_store.create_backup(
                target,
                tool_name=self.name,
                task_id=self.backup_store.current_task_id(),
            )
            _atomic_write_text(target, final_updated)
        except OSError as exc:
            READ_STAMPS.forget(target)
            return ToolResult(ok=False, output=_format_write_os_error(relpath, exc))

        self.backup_store.record_write(backup_entry, target)
        READ_STAMPS.record_content(target, final_updated)
        diff_str = _render_unified_diff(relpath, current_text, updated_text)
        note = ""
        if resolution is not None and resolution.stage in ("trimmed", "fuzzy"):
            percent = round((resolution.similarity or 0.0) * 100)
            note = FUZZY_NOTE.format(percent=percent) + "\n"
        return ToolResult(
            ok=True,
            output=f"Edited {relpath} (backup #{backup_entry.id}).\n{note}{diff_str}",
            changed_files=[relpath],
        )
