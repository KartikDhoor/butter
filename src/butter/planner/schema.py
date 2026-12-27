"""Plan JSON schema, mechanical validator, and rendering (Session 8.3).

Plan text is untrusted data (R-O). Nothing here trusts the planner: every field
is checked mechanically, paths are resolved with the workspace guard, and the
only output that reaches a file or a prompt is rendered by this module.
"""

from __future__ import annotations

import json
import re
from collections.abc import Sequence
from dataclasses import dataclass, replace
from pathlib import Path, PurePosixPath
from typing import Any

from butter.agent.prompts import estimate_tokens
from butter.core import sanitize_untrusted
from butter.permissions.guard import PathEscape, WorkspaceGuard

ALLOWED_TYPES: tuple[str, ...] = ("code", "test", "review")
MAX_UNITS = 12
MAX_TOTAL_FILES = 24
MAX_DESCRIPTION_CHARS = 600
MAX_CONTEXT_TOKENS = 200
MAX_UNIT_FILES = 6

_URL_RE = re.compile(r"(?i)\b(?:https?://|ftp://|www\.)\S+")
_SHELL_LINE_RE = re.compile(
    r"(?m)^\s*(?:\$|>|#!|sudo\b|git\b|pip\b|pip3\b|python\s+-m\s+pip\b|npm\b|"
    r"pnpm\b|yarn\b|rm\b|del\b|curl\b|wget\b|chmod\b|chown\b|systemctl\b)"
)
_INLINE_SHELL_RE = re.compile(
    r"`|&&|\|\||;\s*[A-Za-z]|\|\s*(?:sh|bash|zsh|python\d*|sudo|curl|wget)\b"
)
_DANGEROUS_PUNCT = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f]")


class PlanParseError(ValueError):
    """Raised when planner output is not JSON; `truncated` marks a token cutoff."""

    def __init__(self, message: str, *, truncated: bool = False) -> None:
        super().__init__(message)
        self.truncated = truncated


class PlanValidationError(ValueError):
    """Raised when a parsed plan fails mechanical validation."""

    def __init__(self, errors: Sequence[str]) -> None:
        self.errors: tuple[str, ...] = tuple(errors)
        summary = "; ".join(self.errors) if self.errors else "invalid plan"
        super().__init__(f"Plan validation failed: {summary}")


@dataclass(frozen=True)
class PlanUnit:
    """One ordered unit of work in a plan."""

    id: str
    type: str
    files: tuple[str, ...]
    description: str
    depends_on: tuple[str, ...] = ()
    blocked: bool = False

    def to_record(self) -> dict[str, Any]:
        """Return the JSON record for this unit."""
        record: dict[str, Any] = {
            "id": self.id,
            "type": self.type,
            "files": list(self.files),
            "description": self.description,
            "depends_on": list(self.depends_on),
        }
        if self.blocked:
            record["blocked"] = True
        return record


@dataclass(frozen=True)
class Plan:
    """A validated plan: a task, short context notes, and ordered units."""

    task: str
    context_notes: str
    units: tuple[PlanUnit, ...]

    @property
    def files(self) -> tuple[str, ...]:
        """Return every distinct file in plan order."""
        seen: list[str] = []
        for unit in self.units:
            for relpath in unit.files:
                if relpath not in seen:
                    seen.append(relpath)
        return tuple(seen)

    def to_record(self) -> dict[str, Any]:
        """Return the JSON record for the whole plan."""
        return {
            "task": self.task,
            "context_notes": self.context_notes,
            "units": [unit.to_record() for unit in self.units],
        }

    def find(self, unit_id: str) -> PlanUnit | None:
        """Return the unit with `unit_id`, or None."""
        for unit in self.units:
            if unit.id == unit_id:
                return unit
        return None


def _strip_fences(text: str) -> str:
    """Remove one surrounding ```json fence when the model added one."""
    stripped = text.strip()
    if not stripped.startswith("```"):
        return stripped
    lines = stripped.splitlines()
    if len(lines) < 2:
        return stripped
    lines = lines[1:]
    if lines and lines[-1].strip().startswith("```"):
        lines = lines[:-1]
    return "\n".join(lines).strip()


def parse_plan(text: str, finish_reason: str | None = None) -> dict[str, Any]:
    """Parse planner output into a JSON object.

    A parse failure with a length stop reason is reported as truncated, which the
    repair path treats as invalid (Session 8.3).
    """
    body = _strip_fences(text or "")
    if "<think>" in body.lower():
        from butter.planner.capability import strip_reasoning_blocks

        body = _strip_fences(strip_reasoning_blocks(body))
    if not body:
        raise PlanParseError("Planner returned no text.", truncated=False)
    try:
        data = json.loads(body)
    except json.JSONDecodeError as exc:
        truncated = str(finish_reason or "").strip().lower() in (
            "length",
            "max_tokens",
            "max_output_tokens",
        )
        raise PlanParseError(
            f"Planner output is not valid JSON ({exc.msg} at line {exc.lineno}).",
            truncated=truncated,
        ) from exc
    if not isinstance(data, dict):
        raise PlanParseError("Planner output must be a JSON object.")
    return data


def _clean_text(value: Any) -> str:
    """Return one-line sanitized text for a planner string field."""
    text = "" if value is None else str(value)
    text = _DANGEROUS_PUNCT.sub("", text).strip()
    text = " ".join(text.split())
    return sanitize_untrusted(text)


def _normalize_relpath(raw: str) -> str:
    """Normalize one workspace-relative path string."""
    text = raw.replace("\\", "/").strip()
    while text.startswith("./"):
        text = text[2:]
    return text


def _unit_files(raw: Any, index: int, errors: list[str]) -> tuple[str, ...]:
    """Read the file list for one unit, rejecting bad shapes."""
    if not isinstance(raw, (list, tuple)) or not raw:
        errors.append(f"unit {index} must list at least one file")
        return ()
    files: list[str] = []
    for item in raw:
        if not isinstance(item, str) or not item.strip():
            errors.append(f"unit {index} has a non-string file entry")
            continue
        relpath = _normalize_relpath(item)
        if not relpath:
            errors.append(f"unit {index} has an empty file path")
            continue
        if relpath not in files:
            files.append(relpath)
    if len(files) > MAX_UNIT_FILES:
        errors.append(f"unit {index} lists {len(files)} files (max {MAX_UNIT_FILES})")
    return tuple(files)


def _check_description(raw: Any, index: int, errors: list[str]) -> str:
    """Validate one unit description and return its cleaned text."""
    if not isinstance(raw, str) or not raw.strip():
        errors.append(f"unit {index} has no description")
        return ""
    description = _clean_text(raw)
    if len(description) > MAX_DESCRIPTION_CHARS:
        errors.append(
            f"unit {index} description is {len(description)} chars "
            f"(max {MAX_DESCRIPTION_CHARS})"
        )
    if _URL_RE.search(description):
        errors.append(f"unit {index} description contains a URL (units describe edits only)")
    if _SHELL_LINE_RE.search(description) or _INLINE_SHELL_RE.search(description):
        errors.append(
            f"unit {index} description contains a shell command pattern "
            "(units describe edits only)"
        )
    return description


def _check_path(
    relpath: str, guard: WorkspaceGuard, index: int, errors: list[str]
) -> None:
    """Resolve one path with the workspace guard; never string-compare only."""
    if PurePosixPath(relpath).is_absolute() or relpath.startswith(".."):
        errors.append(f"unit {index} path '{relpath}' is outside the workspace")
        return
    try:
        resolved = guard.resolve_inside(relpath)
    except PathEscape:
        errors.append(f"unit {index} path '{relpath}' is outside the workspace")
        return
    if not resolved.is_relative_to(guard.root):
        errors.append(f"unit {index} path '{relpath}' is outside the workspace")


def validate_plan(
    data: dict[str, Any],
    guard: WorkspaceGuard,
    *,
    max_files_per_unit: int | None = None,
) -> Plan:
    """Validate parsed plan JSON and return a Plan, or raise PlanValidationError."""
    errors: list[str] = []
    task = _clean_text(data.get("task"))
    if not task:
        errors.append("plan has no task statement")
    notes = _clean_text(data.get("context_notes"))
    if estimate_tokens(notes) > MAX_CONTEXT_TOKENS:
        errors.append(
            f"context_notes is ~{estimate_tokens(notes)} tokens (max {MAX_CONTEXT_TOKENS})"
        )

    raw_units = data.get("units")
    if not isinstance(raw_units, (list, tuple)) or not raw_units:
        raise PlanValidationError([*errors, "plan must contain at least one unit"])
    if len(raw_units) > MAX_UNITS:
        errors.append(f"plan has {len(raw_units)} units (max {MAX_UNITS})")

    units: list[PlanUnit] = []
    seen_ids: set[str] = set()
    for index, raw_unit in enumerate(raw_units, start=1):
        if not isinstance(raw_unit, dict):
            errors.append(f"unit {index} is not an object")
            continue
        unit_id = _clean_text(raw_unit.get("id")) or f"u{index}"
        if unit_id in seen_ids:
            errors.append(f"duplicate unit id '{unit_id}'")
        seen_ids.add(unit_id)
        unit_type = _clean_text(raw_unit.get("type")).lower() or "code"
        if unit_type not in ALLOWED_TYPES:
            errors.append(
                f"unit {index} type '{unit_type}' is not one of {', '.join(ALLOWED_TYPES)}"
            )
        files = _unit_files(raw_unit.get("files"), index, errors)
        for relpath in files:
            _check_path(relpath, guard, index, errors)
        if max_files_per_unit is not None and len(files) > max_files_per_unit:
            errors.append(
                f"unit {index} lists {len(files)} files; the worker handles at most "
                f"{max_files_per_unit} per unit"
            )
        description = _check_description(raw_unit.get("description"), index, errors)
        raw_deps = raw_unit.get("depends_on") or []
        deps: list[str] = []
        if not isinstance(raw_deps, (list, tuple)):
            errors.append(f"unit {index} depends_on must be a list")
            raw_deps = []
        for dep in raw_deps:
            dep_id = _clean_text(dep)
            if not dep_id:
                errors.append(f"unit {index} has an empty dependency")
                continue
            if dep_id not in deps:
                deps.append(dep_id)
        units.append(
            PlanUnit(
                id=unit_id,
                type=unit_type,
                files=files,
                description=description,
                depends_on=tuple(deps),
            )
        )

    position = {unit.id: idx for idx, unit in enumerate(units)}
    for idx, unit in enumerate(units):
        for dep in unit.depends_on:
            if dep == unit.id:
                errors.append(f"unit '{unit.id}' depends on itself")
            elif dep not in position:
                errors.append(f"unit '{unit.id}' depends on unknown unit '{dep}'")
            elif position[dep] >= idx:
                errors.append(
                    f"unit '{unit.id}' depends on '{dep}', which is not an earlier unit"
                )

    total_files = {relpath for unit in units for relpath in unit.files}
    if len(total_files) > MAX_TOTAL_FILES:
        errors.append(f"plan touches {len(total_files)} files (max {MAX_TOTAL_FILES})")

    if errors:
        raise PlanValidationError(errors)
    return Plan(task=task, context_notes=notes, units=tuple(units))


def format_validation_errors(errors: Sequence[str]) -> str:
    """Return a short numbered list of validation errors for repair prompts."""
    return "\n".join(f"{i}. {error}" for i, error in enumerate(errors, start=1))


def render_plan_markdown(plan: Plan, task_id: str = "") -> str:
    """Render a plan as markdown for `.butter/plans/<task_id>.md`."""
    header = f"# Plan {task_id}".strip()
    lines = [header, "", f"Task: {plan.task}", ""]
    if plan.context_notes:
        lines.extend([f"Notes: {plan.context_notes}", ""])
    lines.append("Units:")
    for unit in plan.units:
        deps = f" (after {', '.join(unit.depends_on)})" if unit.depends_on else ""
        blocked = " [blocked]" if unit.blocked else ""
        lines.append(
            f"- [{unit.id}] {unit.type}: {', '.join(unit.files)} — "
            f"{unit.description}{deps}{blocked}"
        )
    return "\n".join(lines) + "\n"


def mark_blocked(plan: Plan, unit_id: str) -> Plan:
    """Mark units that depend on `unit_id` as blocked (after a drop)."""
    units = tuple(
        replace(unit, blocked=True) if unit_id in unit.depends_on else unit
        for unit in plan.units
    )
    return replace(plan, units=units)


def plan_paths(workspace_root: str | Path, task_id: str) -> tuple[Path, Path]:
    """Return the JSON and markdown paths for a saved plan."""
    directory = Path(workspace_root).resolve() / ".butter" / "plans"
    return directory / f"{task_id}.json", directory / f"{task_id}.md"
