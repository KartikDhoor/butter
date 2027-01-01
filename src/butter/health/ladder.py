"""Mechanical repair ladder and loop breaker (Session 7.16).

The ladder is a lookup table: error class -> ordered steps. A step is one of
`ENRICH` (add facts to the error text), `AUTO_READ` (read a file directly and
attach a short region), `SUGGEST` (name the next tool call), or `STOP` (tell
the model to stop and ask the user).

Rule R-J: the ladder never performs WRITE, EXEC, or NETWORK actions. It never
uses a registered tool; `AUTO_READ` opens a workspace file read-only. Grouped
output adds at most 200 tokens to one failed `ToolResult`.
"""

from __future__ import annotations

import difflib
import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

from butter.core import ToolResult
from butter.health.taxonomy import (
    ARGS_INVALID,
    ARGS_REPAIRED,
    CMD_DENYLIST,
    CMD_NONZERO,
    CMD_TIMEOUT,
    CONTEXT_OVERFLOW,
    DECISION_CLASSES,
    EDIT_AMBIGUOUS,
    EDIT_NO_MATCH,
    EDIT_STALE,
    EDIT_SYNTAX,
    FETCH_BLOCKED,
    FETCH_NON_TEXT,
    FETCH_TIMEOUT,
    FETCH_TOO_BIG,
    FS_BINARY,
    FS_NOT_FOUND,
    FS_OUTSIDE_WORKSPACE,
    FS_TOO_LARGE,
    MEMORY_ERROR,
    MODEL_MISSING,
    NEXT_ACTIONS,
    PERM_DENIED,
    PROVIDER_BAD_TOOLCALL,
    PROVIDER_DOWN,
    PROVIDER_OOM,
    PROVIDER_RATE_LIMIT,
    PROVIDER_TIMEOUT,
    UNKNOWN,
    WEB_BACKEND_DOWN,
    WEB_BUDGET,
    WEB_EMPTY,
    WEB_JSON_DISABLED,
    WEB_RATE_LIMITED,
)
from butter.permissions.guard import PathEscape, WorkspaceGuard

LadderKind = Literal["ENRICH", "AUTO_READ", "SUGGEST", "STOP"]

MAX_ADDED_TOKENS = 200
CHARS_PER_TOKEN = 4
MAX_ADDED_CHARS = MAX_ADDED_TOKENS * CHARS_PER_TOKEN
MAX_NEAREST_LINES = 20
MAX_PARENT_ENTRIES = 10
MAX_AUTO_READ_LINES = 15


@dataclass(frozen=True)
class LadderStep:
    """One ordered ladder step for an error class."""

    kind: LadderKind
    name: str


LADDER_TABLE: dict[str, tuple[LadderStep, ...]] = {
    FS_NOT_FOUND: (
        LadderStep("ENRICH", "nearest_paths"),
        LadderStep("SUGGEST", "best_match"),
    ),
    FS_OUTSIDE_WORKSPACE: (LadderStep("ENRICH", "workspace_rule"),),
    FS_BINARY: (
        LadderStep("ENRICH", "file_type"),
        LadderStep("SUGGEST", "outline"),
    ),
    FS_TOO_LARGE: (
        LadderStep("ENRICH", "file_size"),
        LadderStep("SUGGEST", "line_range"),
    ),
    EDIT_NO_MATCH: (
        LadderStep("ENRICH", "nearest_region"),
        LadderStep("SUGGEST", "re_edit"),
    ),
    EDIT_AMBIGUOUS: (
        LadderStep("ENRICH", "match_lines"),
        LadderStep("SUGGEST", "more_context"),
    ),
    EDIT_STALE: (
        LadderStep("AUTO_READ", "auto_read"),
        LadderStep("SUGGEST", "re_apply"),
    ),
    EDIT_SYNTAX: (
        LadderStep("ENRICH", "syntax_line"),
        LadderStep("SUGGEST", "fix_line"),
    ),
    ARGS_INVALID: (
        LadderStep("ENRICH", "tool_schema"),
        LadderStep("SUGGEST", "single_call"),
    ),
    ARGS_REPAIRED: (
        LadderStep("ENRICH", "repaired_args"),
        LadderStep("SUGGEST", "resend"),
    ),
    PERM_DENIED: (),
    CMD_TIMEOUT: (
        LadderStep("ENRICH", "last_output"),
        LadderStep("SUGGEST", "shorter_command"),
    ),
    CMD_DENYLIST: (),
    CMD_NONZERO: (
        LadderStep("ENRICH", "last_output"),
        LadderStep("SUGGEST", "fix_cause"),
    ),
    PROVIDER_DOWN: (LadderStep("STOP", "restart_said"),),
    PROVIDER_OOM: (LadderStep("STOP", "oom_settings"),),
    PROVIDER_TIMEOUT: (LadderStep("SUGGEST", "retry_once"),),
    PROVIDER_BAD_TOOLCALL: (LadderStep("SUGGEST", "valid_call"),),
    PROVIDER_RATE_LIMIT: (LadderStep("SUGGEST", "backoff"),),
    CONTEXT_OVERFLOW: (LadderStep("SUGGEST", "compact"),),
    MEMORY_ERROR: (LadderStep("SUGGEST", "reindex"),),
    MODEL_MISSING: (LadderStep("SUGGEST", "pull_or_switch"),),
    WEB_BACKEND_DOWN: (LadderStep("SUGGEST", "web_backend_down"),),
    WEB_JSON_DISABLED: (LadderStep("SUGGEST", "web_json_disabled"),),
    WEB_RATE_LIMITED: (LadderStep("SUGGEST", "web_rate_limited"),),
    WEB_EMPTY: (LadderStep("SUGGEST", "web_rewrite_once"),),
    WEB_BUDGET: (LadderStep("STOP", "web_budget"),),
    FETCH_BLOCKED: (LadderStep("SUGGEST", "web_next_url"),),
    FETCH_TIMEOUT: (LadderStep("SUGGEST", "web_next_url"),),
    FETCH_TOO_BIG: (LadderStep("SUGGEST", "web_next_url"),),
    FETCH_NON_TEXT: (LadderStep("SUGGEST", "web_next_url"),),
    UNKNOWN: (LadderStep("SUGGEST", "verify"),),
}

_STATIC_TEXT: dict[str, str] = {
    "workspace_rule": (
        "All paths must stay inside the workspace root. Do not retry with an "
        "absolute or parent path."
    ),
    "file_type": "This path is a binary file; it cannot be read as text.",
    "file_size": "The file is larger than the read cap.",
    "nearest_region": (
        "The nearest region is shown above. Copy it exactly, including "
        "indentation, or choose a unique surrounding block."
    ),
    "match_lines": (
        "old_text appears more than once. Include the surrounding lines shown "
        "above so it matches one place."
    ),
    "syntax_line": (
        "The write was rolled back, so the file is unchanged. Fix only the "
        "reported line, then re-apply the edit."
    ),
    "repaired_args": "Butter repaired the argument names or types for this call.",
    "last_output": "The last output lines above hold the cause.",
    "restart_said": (
        "The local model server stopped answering. Butter restarts it once and "
        "retries the same model call; the conversation and grants are kept."
    ),
    "oom_settings": (
        "The server ran out of memory. Restart it with fewer GPU layers or a "
        "smaller context."
    ),
    "retry_once": "The provider timed out. Retry the same call once.",
    "valid_call": "Return exactly one tool call that matches the tool schema.",
    "backoff": "Wait for the provider backoff, then retry or use a local model.",
    "compact": "The prompt is too large. Run /compact, then continue.",
    "reindex": "Run 'butter reindex' to rebuild the memory index, then retry.",
    "pull_or_switch": "Pull the model or switch with /model.",
    "web_backend_down": "SearXNG is down; run `butter search setup` or switch backend.",
    "web_json_disabled": "Enable `json` in SearXNG settings.yml under `search.formats`.",
    "web_rate_limited": "Wait briefly or fall back to another search backend.",
    "web_rewrite_once": "Try ONE shorter, less quoted query; stop if it still returns empty.",
    "web_budget": "Per-task web budget reached; answer from the sources already collected.",
    "web_next_url": "Skip this URL and fetch the next result URL from the last search.",
    "verify": "Re-read the error and try a different approach.",
}

_STATIC_SUGGEST: dict[str, str] = {
    "outline": "Call get_file_outline on this file.",
    "line_range": "Call read_file with start_line and end_line.",
    "more_context": "Re-issue edit_file with more surrounding lines.",
    "fix_line": "Re-issue edit_file and change only that line.",
    "single_call": "Send one call with only the documented keys.",
    "resend": "Send the tool call again with the repaired arguments.",
    "shorter_command": "Run a shorter or non-interactive command.",
    "fix_cause": "Fix the cause shown in the output, then rerun the command.",
    "retry_once": "Retry the same call once.",
    "valid_call": "Return one valid tool call.",
    "backoff": "Wait, then retry or switch to a local model.",
    "compact": "Run /compact, then continue.",
    "reindex": "Run 'butter reindex'.",
    "pull_or_switch": "Run butter model pull, or switch with /model.",
    "verify": "Check the arguments and the file state before retrying.",
}

_MAX_EXIT_RE = re.compile(r"^Exit code: (-?\d+)", re.MULTILINE)


def estimate_tokens(text: str) -> int:
    """Estimate tokens with the same chars/4 rule the ladder caps by."""
    return (len(text) + CHARS_PER_TOKEN - 1) // CHARS_PER_TOKEN


def cap_ladder_text(text: str, max_chars: int = MAX_ADDED_CHARS) -> str:
    """Trim ladder text to the fixed character cap without cutting a line."""
    if len(text) <= max_chars:
        return text
    kept: list[str] = []
    used = 0
    reserved = len("... [recovery details truncated]") + 1
    for line in text.splitlines():
        cost = len(line) + 1
        if used + cost > max_chars - reserved:
            break
        kept.append(line)
        used += cost
    kept.append("... [recovery details truncated]")
    return "\n".join(kept)


def nearest_region(file_text: str, old_text: str, *, max_lines: int = MAX_NEAREST_LINES) -> str:
    """Return the file region most similar to `old_text`, with line numbers."""
    file_lines = file_text.splitlines()
    old_lines = [" ".join(line.split()) for line in old_text.splitlines() if line.strip()]
    if not file_lines or not old_lines:
        return ""
    window = max(1, len(old_lines))
    old_join = "\n".join(old_lines)
    best_ratio = -1.0
    best = (0, 0)
    for start in range(len(file_lines)):
        end = min(start + window - 1, len(file_lines) - 1)
        segment = "\n".join(
            " ".join(line.split()) for line in file_lines[start : end + 1]
        )
        ratio = difflib.SequenceMatcher(None, old_join, segment, autojunk=False).ratio()
        if ratio > best_ratio:
            best_ratio = ratio
            best = (start, end)
    start, end = best
    shown_end = min(end, start + max_lines - 1)
    header = (
        f"nearest region ({round(best_ratio * 100)}% similar, "
        f"lines {start + 1}-{end + 1}):"
    )
    lines = [header]
    for index in range(start, shown_end + 1):
        lines.append(f"{index + 1:>4} | {file_lines[index]}")
    if shown_end < end:
        lines.append(f"     | ... [{end - shown_end} more lines]")
    return "\n".join(lines)


def last_output_lines(output: str, limit: int = 20) -> str:
    """Return the last `limit` non-empty lines of tool output."""
    lines = [line for line in output.splitlines() if line.strip()]
    return "\n".join(lines[-limit:])


class RepairLadder:
    """Apply the read-only recovery table to one failed tool result."""

    def __init__(
        self,
        guard: WorkspaceGuard | None = None,
        *,
        workspace_root: str | Path | None = None,
        schema_for: Any = None,
        max_chars: int = MAX_ADDED_CHARS,
    ) -> None:
        root = workspace_root if workspace_root is not None else (guard.root if guard else None)
        self.workspace_root = Path(root) if root is not None else None
        self.guard = guard or (WorkspaceGuard(root=root) if root is not None else None)
        self.schema_for = schema_for
        self.max_chars = max_chars

    def apply(
        self,
        error_class: str,
        result: ToolResult,
        *,
        tool_name: str = "",
        args: dict[str, Any] | None = None,
        attempt: int = 1,
    ) -> ToolResult:
        """Return the failed result with capped, read-only recovery details."""
        if error_class in DECISION_CLASSES or self.workspace_root is None:
            return result
        out_low = (result.output or "").lower()
        if "protected folders" in out_low or "is an internal folder" in out_low:
            msg = (
                "Do not read or write inside .butter/ or .git/; they are Butter's "
                "internal folders. Use the real file path in the workspace (for example "
                "hello.py). To undo a change use Butter's undo command, not the backup files. "
                "If the user asked about this folder, tell them it is internal and cannot be "
                "shown; do not answer with a different listing."
            )
            result.output = f"{result.output}\n\n[recovery]\n{msg}"
            result.ladder_step = "internal_folder"
            return result
        steps = LADDER_TABLE.get(error_class, ())
        sections: list[str] = []
        names: list[str] = []
        for step in steps:
            text = self._run_step(
                step, error_class, result.output, tool_name=tool_name, args=args or {},
                attempt=attempt,
            )
            if text:
                sections.append(text)
                names.append(step.name)
        if not sections:
            return result
        body = cap_ladder_text("\n".join(sections), self.max_chars)
        result.output = f"{result.output}\n\n[recovery]\n{body}"
        result.ladder_step = ",".join(names)
        return result

    # -- step dispatch --------------------------------------------------------

    def _run_step(
        self,
        step: LadderStep,
        error_class: str,
        output: str,
        *,
        tool_name: str,
        args: dict[str, Any],
        attempt: int,
    ) -> str:
        if step.kind == "ENRICH":
            return self._enrich(
                step.name, error_class, output, args=args, tool_name=tool_name
            )
        if step.kind == "AUTO_READ":
            return self._auto_read(args)
        if step.kind == "SUGGEST":
            return self._suggest(
                step.name,
                error_class,
                args=args,
                attempt=attempt,
                tool_name=tool_name,
            )
        if step.kind == "STOP":
            return f"Stop and ask the user: {NEXT_ACTIONS.get(error_class, '')}"
        return ""

    def _enrich(
        self,
        name: str,
        error_class: str,
        output: str,
        *,
        args: dict[str, Any],
        tool_name: str,
    ) -> str:
        if name == "nearest_paths":
            return self._nearest_paths(args)
        if name == "nearest_region":
            path = self._resolve(args.get("path"))
            old_text = args.get("old_text")
            if path is None or not path.is_file() or not isinstance(old_text, str):
                return _STATIC_TEXT[name]
            text = self._read_text(path)
            region = nearest_region(text, old_text)
            return region or _STATIC_TEXT[name]
        if name == "file_size":
            path = self._resolve(args.get("path"))
            if path is not None and path.is_file():
                try:
                    size = path.stat().st_size
                except OSError:
                    size = 0
                return f"{_STATIC_TEXT[name]} Size: {size} bytes."
            return _STATIC_TEXT[name]
        if name == "syntax_line":
            match = re.search(r"(?i)(line \d+(?:, column \d+)?)", output)
            location = f"The reported error is at {match.group(1)}. " if match else ""
            extra = ""
            if re.search(
                r"(?i)(?:syntax error.*)?unterminated (?:f-)?string literal",
                output,
            ):
                extra = (
                    " A quote broke across two lines: the \\n escape inside the string was "
                    "turned into a real line break. Write the two characters backslash and n, "
                    "or avoid the escape (use print(), chr(10), or a triple-quoted string)."
                )
            return f"{location}{_STATIC_TEXT[name]}{extra}"
        if name == "tool_schema":
            extra_mem = (
                " (forget/update need id: integer; call memory recall first to get ids)"
                if tool_name == "memory"
                else ""
            )
            if callable(self.schema_for) and tool_name:
                schema = self.schema_for(tool_name)
                if schema:
                    compact = json.dumps(schema, separators=(",", ":"))
                    return f"Schema for this tool: {compact}{extra_mem}"
            return f"{_STATIC_SUGGEST['single_call']}{extra_mem}"
        if name == "last_output":
            tail = last_output_lines(output)
            exit_match = _MAX_EXIT_RE.search(output)
            exit_line = f"Exit code: {exit_match.group(1)}. " if exit_match else ""
            return f"{exit_line}{_STATIC_TEXT[name]}\n{tail}" if tail else exit_line.strip()
        return _STATIC_TEXT.get(name, "")

    def _suggest(
        self,
        name: str,
        error_class: str,
        *,
        args: dict[str, Any],
        attempt: int,
        tool_name: str = "",
    ) -> str:
        if name == "best_match":
            path = self._resolve(args.get("path"))
            if tool_name in ("edit_file", "edit"):
                fname = (
                    path.name
                    if path is not None
                    else Path(str(args.get("path", "file"))).name
                )
                return (
                    f"'{fname}' does not exist. Create it with write_file "
                    "(pass the full content); do not use edit_file for new files."
                )
            best = self._best_match(path)
            if best:
                return f"Suggested next step: call read_file on '{best}'."
            return "Suggested next step: call list_files on the parent folder."
        if name == "re_edit":
            path = self._resolve(args.get("path"))
            lines = self._line_count(path)
            if attempt >= 2 and lines is not None and lines < 120:
                return (
                    f"Suggested next step: the edit failed twice; call write_file "
                    f"to replace this {lines}-line file."
                )
            return (
                "Suggested next step: re-issue edit_file with the exact text "
                "from the region above."
            )
        if name == "re_apply":
            return "Suggested next step: re-apply the edit now that the file was re-read."
        if name == "fix_line":
            path = self._resolve(args.get("path"))
            if path is not None and not path.exists():
                return "Suggested next step: Re-issue write_file with the fixed line."
        suggestion = _STATIC_SUGGEST.get(
            name, NEXT_ACTIONS.get(error_class, "")
        )
        return f"Suggested next step: {suggestion}"

    # -- helpers --------------------------------------------------------------

    def _resolve(self, value: Any) -> Path | None:
        if not isinstance(value, str) or not value.strip() or self.workspace_root is None:
            return None
        if self.guard is not None:
            try:
                return self.guard.resolve_inside(value)
            except PathEscape:
                return None
        return (self.workspace_root / value).resolve()

    def _read_text(self, path: Path) -> str:
        try:
            return path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            return ""

    def _line_count(self, path: Path | None) -> int | None:
        if path is None or not path.is_file():
            return None
        try:
            return len(path.read_text(encoding="utf-8", errors="replace").splitlines())
        except OSError:
            return None

    def _nearest_paths(self, args: dict[str, Any]) -> str:
        path = self._resolve(args.get("path"))
        if path is None:
            return "The requested path is outside the workspace."
        parent = path.parent
        if not parent.is_dir():
            return f"The parent folder '{parent.name}' does not exist."
        try:
            names = sorted(entry.name for entry in parent.iterdir())
        except OSError:
            return ""
        shown = names[:MAX_PARENT_ENTRIES]
        listing = ", ".join(shown) if shown else "(empty)"
        extra = len(names) - len(shown)
        suffix = f", ... [{extra} more]" if extra > 0 else ""
        return (
            f"'{path.name}' was not found in '{parent.name or '.'}'. "
            f"Entries: {listing}{suffix}"
        )

    def _best_match(self, path: Path | None) -> str:
        if path is None or not path.parent.is_dir():
            return ""
        try:
            names = [entry.name for entry in path.parent.iterdir() if entry.is_file()]
        except OSError:
            return ""
        matches = difflib.get_close_matches(path.name, names, n=1, cutoff=0.6)
        if not matches:
            return ""
        ratio = difflib.SequenceMatcher(None, path.name, matches[0], autojunk=False).ratio()
        if ratio < 0.8:
            return ""
        return str((path.parent / matches[0]).name)

    def _auto_read(self, args: dict[str, Any]) -> str:
        path = self._resolve(args.get("path"))
        if path is None or not path.is_file():
            return "The file is still not readable; call read_file to check it."
        text = self._read_text(path)
        if not text:
            return "The file is empty or unreadable."
        old_text = args.get("old_text")
        if isinstance(old_text, str) and old_text.strip():
            region = nearest_region(text, old_text)
            if region:
                return f"Auto-read '{path.name}':\n{region}"
        lines = text.splitlines()[:MAX_AUTO_READ_LINES]
        numbered = "\n".join(f"{idx:>4} | {line}" for idx, line in enumerate(lines, 1))
        more = len(text.splitlines()) - len(lines)
        suffix = f"\n... [{more} more lines]" if more > 0 else ""
        return f"Auto-read '{path.name}' ({len(text.splitlines())} lines):\n{numbered}{suffix}"


@dataclass
class LoopBreaker:
    """Stop a task when the same (tool, error_class, path) repeats three times."""

    limit: int = 3
    _key: tuple[str, str, str] | None = None
    _count: int = 0
    _error_class: str = ""
    _attempted_steps: list[str] | None = None

    def observe(self, tool: str, error_class: str | None, path: str = "") -> bool:
        """Record one failure; return True when the limit is reached."""
        if not error_class or error_class in DECISION_CLASSES:
            return False
        key = (tool, error_class, path)
        if key == self._key:
            self._count += 1
        else:
            self._key = key
            self._count = 1
            self._error_class = error_class
        return self._count >= self.limit

    def record_step(self, step: str | None) -> None:
        """Remember a ladder step name for the final stuck message."""
        if not step:
            return
        if self._attempted_steps is None:
            self._attempted_steps = []
        if step not in self._attempted_steps:
            self._attempted_steps.append(step)

    def reset(self) -> None:
        """Clear the counter after a success or a different failure."""
        self._key = None
        self._count = 0
        self._attempted_steps = []

    def count(self) -> int:
        """Return the current same-failure count."""
        return self._count

    def error_class(self) -> str:
        """Return the class of the current same-failure run."""
        return self._error_class

    def attempted_steps(self) -> str:
        """Return a comma-separated summary of the ladder steps tried."""
        return ", ".join(self._attempted_steps or []) or "none"

    def reason(self) -> str:
        """Return the one-line stuck reason with the class and next action."""
        action = NEXT_ACTIONS.get(self._error_class, NEXT_ACTIONS["UNKNOWN"])
        return (
            f"Stopped after {self._count} failed tool calls (identical "
            f"{self._error_class or 'UNKNOWN'}). "
            f"Ladder steps tried: {self.attempted_steps()}. Next: {action}"
        )
