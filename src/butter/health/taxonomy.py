"""Failure taxonomy for Butter tool and provider calls (Session 7.15).

One table maps known exception types, pipeline steps, and message patterns to
one stable error class. Tools keep their existing messages; only the executor
and the agent loop call this module. `PERM_DENIED` and `CMD_DENYLIST` are
decisions, not failures: their events use `kind=decision` and do not count
toward the stuck counter.

Part 7 Section 11.1 defines the classes. The ledger event shape matches
Appendix B:

    failure {ts, session, task_id, turn, tool, error_class, path, model,
             provider, attempt, ladder_step, recovered, kind}

See `docs/adr/ADR-16-self-healing-ledger-and-ladder.md`.
"""

from __future__ import annotations

import re
import sqlite3
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any

FS_NOT_FOUND = "FS_NOT_FOUND"
FS_OUTSIDE_WORKSPACE = "FS_OUTSIDE_WORKSPACE"
FS_BINARY = "FS_BINARY"
FS_TOO_LARGE = "FS_TOO_LARGE"
EDIT_NO_MATCH = "EDIT_NO_MATCH"
EDIT_AMBIGUOUS = "EDIT_AMBIGUOUS"
EDIT_STALE = "EDIT_STALE"
EDIT_SYNTAX = "EDIT_SYNTAX"
ARGS_INVALID = "ARGS_INVALID"
ARGS_REPAIRED = "ARGS_REPAIRED"
PERM_DENIED = "PERM_DENIED"
CMD_TIMEOUT = "CMD_TIMEOUT"
CMD_DENYLIST = "CMD_DENYLIST"
CMD_NONZERO = "CMD_NONZERO"
PROVIDER_DOWN = "PROVIDER_DOWN"
PROVIDER_OOM = "PROVIDER_OOM"
PROVIDER_TIMEOUT = "PROVIDER_TIMEOUT"
PROVIDER_BAD_TOOLCALL = "PROVIDER_BAD_TOOLCALL"
PROVIDER_RATE_LIMIT = "PROVIDER_RATE_LIMIT"
CONTEXT_OVERFLOW = "CONTEXT_OVERFLOW"
MEMORY_ERROR = "MEMORY_ERROR"
MODEL_MISSING = "MODEL_MISSING"
WEB_BACKEND_DOWN = "WEB_BACKEND_DOWN"
WEB_JSON_DISABLED = "WEB_JSON_DISABLED"
WEB_RATE_LIMITED = "WEB_RATE_LIMITED"
WEB_EMPTY = "WEB_EMPTY"
WEB_BUDGET = "WEB_BUDGET"
FETCH_BLOCKED = "FETCH_BLOCKED"
FETCH_TIMEOUT = "FETCH_TIMEOUT"
FETCH_TOO_BIG = "FETCH_TOO_BIG"
FETCH_NON_TEXT = "FETCH_NON_TEXT"
UNKNOWN = "UNKNOWN"

ERROR_CLASSES: tuple[str, ...] = (
    FS_NOT_FOUND,
    FS_OUTSIDE_WORKSPACE,
    FS_BINARY,
    FS_TOO_LARGE,
    EDIT_NO_MATCH,
    EDIT_AMBIGUOUS,
    EDIT_STALE,
    EDIT_SYNTAX,
    ARGS_INVALID,
    ARGS_REPAIRED,
    PERM_DENIED,
    CMD_TIMEOUT,
    CMD_DENYLIST,
    CMD_NONZERO,
    PROVIDER_DOWN,
    PROVIDER_OOM,
    PROVIDER_TIMEOUT,
    PROVIDER_BAD_TOOLCALL,
    PROVIDER_RATE_LIMIT,
    CONTEXT_OVERFLOW,
    MEMORY_ERROR,
    MODEL_MISSING,
    WEB_BACKEND_DOWN,
    WEB_JSON_DISABLED,
    WEB_RATE_LIMITED,
    WEB_EMPTY,
    WEB_BUDGET,
    FETCH_BLOCKED,
    FETCH_TIMEOUT,
    FETCH_TOO_BIG,
    FETCH_NON_TEXT,
    UNKNOWN,
)

DECISION_CLASSES: frozenset[str] = frozenset({PERM_DENIED, CMD_DENYLIST})

#: One concrete next action per class, used by the loop breaker and doctor.
NEXT_ACTIONS: dict[str, str] = {
    FS_NOT_FOUND: "Call read_file or list_files with the corrected path.",
    FS_OUTSIDE_WORKSPACE: "Use a relative path inside the workspace.",
    FS_BINARY: "Use search_files or pick a text file.",
    FS_TOO_LARGE: "Read a line range or use get_file_outline.",
    EDIT_NO_MATCH: "Re-read the file and copy the exact text, indentation included.",
    EDIT_AMBIGUOUS: "Add more surrounding lines so old_text matches once.",
    EDIT_STALE: "Re-read the file, then re-apply the edit.",
    EDIT_SYNTAX: "Fix only the reported line, then re-apply the edit.",
    ARGS_INVALID: "Send only the documented keys with the right types.",
    ARGS_REPAIRED: "Re-send the tool call with the repaired arguments.",
    PERM_DENIED: "Ask the user or choose an allowed alternative.",
    CMD_TIMEOUT: "Run a shorter or non-interactive command.",
    CMD_DENYLIST: "Choose a safer workspace-scoped command.",
    CMD_NONZERO: "Read the last output lines and fix the cause.",
    PROVIDER_DOWN: "Start or restart the model server, then retry.",
    PROVIDER_OOM: "Lower ngl or ctx, then retry.",
    PROVIDER_TIMEOUT: "Retry once; if it repeats, use a smaller model or context.",
    PROVIDER_BAD_TOOLCALL: "Return one valid tool call that matches the schema.",
    PROVIDER_RATE_LIMIT: "Wait for the backoff, then retry or use a local model.",
    CONTEXT_OVERFLOW: "Compact the conversation, then retry.",
    MEMORY_ERROR: "Run butter reindex, then retry the memory operation.",
    MODEL_MISSING: "Pull the model or switch with /model.",
    WEB_BACKEND_DOWN: "Start SearXNG or fall back to the configured backup search backend.",
    WEB_JSON_DISABLED: "Enable json under search.formats in SearXNG settings.yml.",
    WEB_RATE_LIMITED: "Wait briefly or fall back to another search backend.",
    WEB_EMPTY: "Try one shorter, less quoted search query.",
    WEB_BUDGET: "Answer from the sources already collected in this task.",
    FETCH_BLOCKED: "Pick the next result URL from the last search.",
    FETCH_TIMEOUT: "Skip this slow URL and pick another result.",
    FETCH_TOO_BIG: "Skip this oversized page and pick another result.",
    FETCH_NON_TEXT: "Skip binary/non-text content and pick another result.",
    UNKNOWN: "Re-read the error and try a different approach.",
}

_STEP_CLASSES: dict[str, str] = {
    "validate_failed": ARGS_INVALID,
    "args_repaired": ARGS_REPAIRED,
    "confine_failed": FS_OUTSIDE_WORKSPACE,
    "permission_denied": PERM_DENIED,
    "lookup_failed": ARGS_INVALID,
    "inactive_mcp_tool": ARGS_INVALID,
}

#: Ordered pattern table. The first match wins.
_TOOL_FAILURE_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    (
        re.compile(
            r"(?i)path confinement escape|outside the workspace|outside workspace|"
            r"path traversal|resolves outside"
        ),
        FS_OUTSIDE_WORKSPACE,
    ),
    (re.compile(r"(?i)blocked by denylist"), CMD_DENYLIST),
    (re.compile(r"(?i)WEB_JSON_DISABLED|http 403.*json|enable `json`"), WEB_JSON_DISABLED),
    (
        re.compile(r"(?i)WEB_BACKEND_DOWN|searxng is unreachable|searxng timed out"),
        WEB_BACKEND_DOWN,
    ),
    (re.compile(r"(?i)WEB_RATE_LIMITED|http 429.*rate"), WEB_RATE_LIMITED),
    (re.compile(r"(?i)WEB_EMPTY|0 usable results"), WEB_EMPTY),
    (re.compile(r"(?i)WEB_BUDGET|per-task (?:search|fetch) limit"), WEB_BUDGET),
    (re.compile(r"(?i)FETCH_BLOCKED|captcha|http 403"), FETCH_BLOCKED),
    (re.compile(r"(?i)FETCH_NON_TEXT|refused binary content"), FETCH_NON_TEXT),
    (re.compile(r"(?i)FETCH_TOO_BIG|exceeded \d+ bytes"), FETCH_TOO_BIG),
    (re.compile(r"(?i)request timed out after \d+ seconds while fetching"), FETCH_TIMEOUT),
    (re.compile(r"(?i)command timed out|timed out after \d+ ?s"), CMD_TIMEOUT),
    (re.compile(r"(?i)syntax error in '"), EDIT_SYNTAX),
    (
        re.compile(r"(?i)file changed on disk|would clobber|refused to (?:write|edit)"),
        EDIT_STALE,
    ),
    (re.compile(r"(?i)old_text matches \d+ places"), EDIT_AMBIGUOUS),
    (
        re.compile(r"(?i)old_text not found|old_text must be non-empty|re-read the file"),
        EDIT_NO_MATCH,
    ),
    (re.compile(r"(?i)cannot read binary file"), FS_BINARY),
    (re.compile(r"(?i)content too large|too large \(\d+ bytes"), FS_TOO_LARGE),
    (
        re.compile(
            r"(?i)file not found|directory not found|search path not found|not found:"
        ),
        FS_NOT_FOUND,
    ),
    (re.compile(r"(?i)permission denied|denied by policy"), PERM_DENIED),
    (
        re.compile(r"(?i)context (?:window|length)|context overflow|too many tokens"),
        CONTEXT_OVERFLOW,
    ),
    (
        re.compile(
            r"(?i)missing required argument|schema validation error|"
            r"invalid type for|missing required property"
        ),
        ARGS_INVALID,
    ),
    (re.compile(r"(?i)^exit code: [1-9]\d*"), CMD_NONZERO),
)

_PATH_KEYS: tuple[str, ...] = (
    "path",
    "filepath",
    "file",
    "dir",
    "directory",
    "target",
    "source",
    "dest",
    "destination",
)


def now_iso() -> str:
    """Return the current UTC time as an ISO string."""
    return datetime.now(timezone.utc).isoformat()


def path_from_args(args: dict[str, Any] | None) -> str:
    """Return the first path-like argument value, or an empty string."""
    if not args:
        return ""
    for key in _PATH_KEYS:
        value = args.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    return ""


def classify_tool_failure(
    tool_name: str,
    output: str,
    *,
    step: str = "executed",
    exc: BaseException | None = None,
    repaired: bool = False,
) -> str:
    """Map one failed tool result to a stable error class.

    Args:
        tool_name: Name of the tool that failed.
        output: The result text (message patterns live here).
        step: Executor step that failed (`executed` for a tool error).
        exc: Optional exception raised during execution.
        repaired: True when the argument repair step changed the arguments.
    """
    if step in _STEP_CLASSES:
        if step == "validate_failed" and repaired:
            return ARGS_REPAIRED
        return _STEP_CLASSES[step]
    if exc is not None:
        if isinstance(exc, TimeoutError):
            return CMD_TIMEOUT
        if isinstance(exc, FileNotFoundError):
            return FS_NOT_FOUND
        if isinstance(exc, PermissionError):
            return PERM_DENIED
        if isinstance(exc, sqlite3.DatabaseError):
            return MEMORY_ERROR
    if tool_name == "memory":
        low_out = (output or "").lower()
        if any(
            k in low_out
            for k in ("is required", "invalid", "do not store", "not found", "missing")
        ):
            return ARGS_INVALID
        return MEMORY_ERROR
    for pattern, error_class in _TOOL_FAILURE_PATTERNS:
        if pattern.search(output or ""):
            return error_class
    return UNKNOWN


def classify_provider_failure(exc: BaseException) -> str:
    """Map one provider exception to a stable error class."""
    from butter.providers.base import (
        ContextOverflow,
        ModelNotFound,
        ProviderUnavailable,
        RateLimited,
    )

    if isinstance(exc, RateLimited):
        return PROVIDER_RATE_LIMIT
    if isinstance(exc, ContextOverflow):
        return CONTEXT_OVERFLOW
    if isinstance(exc, ModelNotFound) or type(exc).__name__ == "OllamaModelNotFoundError":
        return MODEL_MISSING

    text = str(exc).lower()
    if "out of memory" in text or "outofmemory" in text or re.search(r"\boom\b", text):
        return PROVIDER_OOM
    if isinstance(exc, ProviderUnavailable):
        if "timed out" in text or "timeout" in text:
            return PROVIDER_TIMEOUT
        return PROVIDER_DOWN
    if "malformed tool call" in text or ("tool call" in text and "invalid" in text):
        return PROVIDER_BAD_TOOLCALL
    from butter.providers.base import ProviderError

    if isinstance(exc, ProviderError):
        return PROVIDER_DOWN
    if isinstance(exc, TimeoutError):
        return PROVIDER_TIMEOUT
    if isinstance(exc, ConnectionError):
        return PROVIDER_DOWN
    return UNKNOWN


@dataclass(frozen=True)
class FailureEvent:
    """One failure or decision ledger row (audit JSONL + index.db)."""

    ts: str
    session: str
    task_id: str
    turn: int
    tool: str
    error_class: str
    path: str = ""
    model: str = ""
    provider: str = ""
    attempt: int = 1
    ladder_step: str = ""
    recovered: bool = False
    kind: str = "failure"

    @property
    def is_decision(self) -> bool:
        """True for a policy decision that is not a model failure."""
        return self.kind == "decision" or self.error_class in DECISION_CLASSES

    def to_record(self) -> dict[str, Any]:
        """Return the masked-ready JSONL record (audit logger masks values)."""
        return {
            "t": self.ts,
            "type": "failure",
            "ts": self.ts,
            "session": self.session,
            "task_id": self.task_id,
            "turn": self.turn,
            "tool": self.tool,
            "error_class": self.error_class,
            "path": self.path,
            "model": self.model,
            "provider": self.provider,
            "attempt": self.attempt,
            "ladder_step": self.ladder_step,
            "recovered": 1 if self.recovered else 0,
            "kind": self.kind,
        }

    @classmethod
    def from_record(cls, data: dict[str, Any]) -> FailureEvent | None:
        """Build an event from a JSONL record, or None when it is not one."""
        if not isinstance(data, dict) or data.get("type") != "failure":
            return None
        try:
            return cls(
                ts=str(data.get("ts") or data.get("t") or ""),
                session=str(data.get("session", "")),
                task_id=str(data.get("task_id", "")),
                turn=int(data.get("turn", 0) or 0),
                tool=str(data.get("tool", "")),
                error_class=str(data.get("error_class", UNKNOWN)),
                path=str(data.get("path", "")),
                model=str(data.get("model", "")),
                provider=str(data.get("provider", "")),
                attempt=int(data.get("attempt", 1) or 1),
                ladder_step=str(data.get("ladder_step", "")),
                recovered=bool(data.get("recovered", 0)),
                kind=str(data.get("kind", "failure") or "failure"),
            )
        except (TypeError, ValueError):
            return None


def event_for(
    *,
    tool: str,
    error_class: str,
    session: str = "",
    task_id: str = "",
    turn: int = 0,
    path: str = "",
    model: str = "",
    provider: str = "",
    attempt: int = 1,
    ladder_step: str = "",
    recovered: bool = False,
    ts: str = "",
) -> FailureEvent:
    """Build one event with `kind=decision` for the two decision classes."""
    return FailureEvent(
        ts=ts or now_iso(),
        session=session,
        task_id=task_id,
        turn=turn,
        tool=tool,
        error_class=error_class,
        path=path,
        model=model,
        provider=provider,
        attempt=attempt,
        ladder_step=ladder_step,
        recovered=recovered,
        kind="decision" if error_class in DECISION_CLASSES else "failure",
    )
