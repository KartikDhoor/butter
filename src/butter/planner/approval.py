"""Plan preview, edit, drop, and approval (Session 8.5).

The human sees the plan before the worker touches a file (R-M). Approval
defaults to `ask`; `auto` is an explicit opt-in and still stops when the plan
has validation warnings or touches more files than the worker allows.
"""

from __future__ import annotations

import json
import os
import shlex
import subprocess
import sys
import tempfile
import time
from collections.abc import Callable
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any, Literal, TextIO

from butter.planner.schema import (
    Plan,
    PlanUnit,
    PlanValidationError,
    mark_blocked,
    plan_paths,
    render_plan_markdown,
    validate_plan,
)

ApprovalDecision = Literal["approve", "cancel", "plan-only", "replan"]
APPROVAL_TIMEOUT_SECONDS = 600.0
AUTO_APPROVE_SECONDS = 3.0


@dataclass(frozen=True)
class ApprovalResult:
    """Outcome of one approval prompt."""

    decision: ApprovalDecision
    plan: Plan
    note: str = ""


def format_plan_panel(
    plan: Plan,
    *,
    provider: str,
    model: str,
    review_cost: float | None = None,
    escalation_cost: float | None = None,
    warnings: tuple[str, ...] = (),
    worker_prompt_tokens: int | None = None,
) -> str:
    """Render the one-screen plan panel shown before execution."""
    lines = [
        f"Plan from {provider} ({model}) — {len(plan.units)} unit(s), "
        f"{len(plan.files)} file(s)",
        f"Task: {plan.task}",
    ]
    if plan.context_notes:
        lines.append(f"Notes: {plan.context_notes}")
    lines.append("")
    for index, unit in enumerate(plan.units, start=1):
        deps = f" after {', '.join(unit.depends_on)}" if unit.depends_on else ""
        blocked = "  [BLOCKED: dependency dropped]" if unit.blocked else ""
        lines.append(
            f"  {index}. [{unit.id}] {unit.type}: {', '.join(unit.files)}{deps}{blocked}"
        )
        lines.append(f"     {unit.description}")
        if worker_prompt_tokens is not None:
            lines.append(f"     est. worker prompt: ~{worker_prompt_tokens} tokens")
    estimates: list[str] = []
    if review_cost is not None:
        estimates.append(f"review ~${review_cost:.4f}")
    if escalation_cost is not None:
        estimates.append(f"escalation ~${escalation_cost:.4f}")
    if estimates:
        lines.append("Estimated cloud cost: " + ", ".join(estimates))
    for warning in warnings:
        lines.append(f"WARNING: {warning}")
    lines.append("")
    lines.append("[a] approve  [e] edit a unit  [d] drop a unit  [r] re-plan  [n] cancel")
    return "\n".join(lines)


def edit_unit(plan: Plan, unit_id: str, description: str) -> Plan:
    """Return the plan with one unit's description replaced (no validation)."""
    unit = plan.find(unit_id)
    if unit is None:
        raise KeyError(f"Unknown unit id '{unit_id}'.")
    clean = " ".join(description.split())
    units = tuple(
        replace(item, description=clean) if item.id == unit_id else item
        for item in plan.units
    )
    return replace(plan, units=units)


def edit_unit_interactive(
    plan: Plan,
    unit_id: str,
    inline: str = "",
    *,
    input_fn: Callable[[str], str] | None = None,
    editor: str | None = None,
    run_fn: Callable[[list[str]], Any] | None = None,
) -> Plan:
    """Replace a unit description from an inline string, prompt, or `$EDITOR`."""
    unit = plan.find(unit_id)
    if unit is None:
        raise KeyError(f"Unknown unit id '{unit_id}'.")
    description = inline.strip()
    if not description and input_fn is not None:
        try:
            description = input_fn(f"New description for {unit_id}: ").strip()
        except (KeyboardInterrupt, EOFError):
            description = ""
    if not description:
        chosen_editor = editor if editor is not None else os.environ.get("EDITOR", "")
        if chosen_editor:
            with tempfile.NamedTemporaryFile(
                mode="w+", suffix=".txt", encoding="utf-8", delete=False
            ) as handle:
                handle.write(unit.description)
                temp_name = handle.name
            try:
                command = shlex.split(chosen_editor, posix=os.name != "nt")
                if command:
                    argv = [*command, temp_name]
                    if run_fn is not None:
                        run_fn(argv)
                    else:
                        subprocess.run(argv, check=False)
                with open(temp_name, encoding="utf-8") as handle:
                    description = handle.read().strip()
            finally:
                try:
                    os.unlink(temp_name)
                except OSError:
                    pass
    if not description:
        raise ValueError("Empty description; unit left unchanged.")
    return edit_unit(plan, unit_id, description)


def drop_unit(plan: Plan, unit_id: str) -> Plan:
    """Remove one unit; units that depended on it become blocked."""
    if plan.find(unit_id) is None:
        raise KeyError(f"Unknown unit id '{unit_id}'.")
    remaining = tuple(unit for unit in plan.units if unit.id != unit_id)
    return mark_blocked(replace(plan, units=remaining), unit_id)


def revalidate(
    plan: Plan,
    guard: Any,
    *,
    max_files_per_unit: int | None = None,
) -> tuple[Plan, tuple[str, ...]]:
    """Re-run mechanical validation after an edit or drop."""
    try:
        validated = validate_plan(
            plan.to_record(), guard, max_files_per_unit=max_files_per_unit
        )
    except PlanValidationError as exc:
        return plan, exc.errors
    blocked = {unit.id: unit.blocked for unit in plan.units}
    units = tuple(
        replace(unit, blocked=True) if blocked.get(unit.id) else unit
        for unit in validated.units
    )
    return replace(validated, units=units), ()


def save_plan(
    workspace_root: str | Path, plan: Plan, task_id: str
) -> tuple[Path, Path]:
    """Write `.butter/plans/<task_id>.json` and `.md` atomically."""
    json_path, md_path = plan_paths(workspace_root, task_id)
    json_path.parent.mkdir(parents=True, exist_ok=True)
    payload = {**plan.to_record(), "task_id": task_id}
    tmp_json = json_path.with_suffix(".json.tmp")
    tmp_json.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    tmp_json.replace(json_path)
    tmp_md = md_path.with_suffix(".md.tmp")
    tmp_md.write_text(render_plan_markdown(plan, task_id), encoding="utf-8")
    tmp_md.replace(md_path)
    return json_path, md_path


def load_plan(workspace_root: str | Path, task_id: str, guard: Any) -> Plan:
    """Load and re-validate a saved plan."""
    json_path, _ = plan_paths(workspace_root, task_id)
    data = json.loads(json_path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise PlanValidationError(["saved plan is not a JSON object"])
    return validate_plan(data, guard)


def list_plans(workspace_root: str | Path) -> tuple[str, ...]:
    """Return saved plan task ids, newest first."""
    directory = Path(workspace_root).resolve() / ".butter" / "plans"
    if not directory.is_dir():
        return ()
    entries = [path.stem for path in directory.glob("*.json") if path.is_file()]
    return tuple(sorted(entries, reverse=True))


def request_approval(
    plan: Plan,
    *,
    mode: str,
    input_fn: Callable[[str], str],
    output: TextIO | None = None,
    provider: str = "",
    model: str = "",
    warnings: tuple[str, ...] = (),
    max_files: int | None = None,
    revalidate_fn: Callable[[Plan], tuple[Plan, tuple[str, ...]]] | None = None,
    clock: Callable[[], float] = time.monotonic,
    sleep: Callable[[float], None] = time.sleep,
    timeout_seconds: float = APPROVAL_TIMEOUT_SECONDS,
    auto_seconds: float = AUTO_APPROVE_SECONDS,
) -> ApprovalResult:
    """Show the plan panel and read the human's decision."""
    out = output if output is not None else sys.stdout
    active = plan
    notes: list[str] = []
    for _attempt in range(50):
        warning_text = active_warnings(warnings, active, max_files)
        panel_warnings = tuple(warning_text.split("; ")) if warning_text else ()
        out.write(
            format_plan_panel(
                active,
                provider=provider,
                model=model,
                warnings=panel_warnings,
            )
            + "\n"
        )
        out.flush()
        if mode == "never":
            out.write(
                "[planner] approve = never: the plan is saved and no worker call is made.\n"
            )
            out.flush()
            return ApprovalResult("plan-only", active, "; ".join(notes))
        if mode == "auto" and not panel_warnings:
            out.write(
                f"[planner] Auto-approved in {auto_seconds:.0f}s (approve = auto).\n"
            )
            out.flush()
            sleep(auto_seconds)
            return ApprovalResult("approve", active, "; ".join(notes))

        started = clock()
        try:
            answer = input_fn("Plan [a/e/d/r/n]: ").strip().lower()
        except (KeyboardInterrupt, EOFError):
            return ApprovalResult("cancel", active, "approval cancelled")
        if clock() - started > timeout_seconds:
            out.write("[planner] Approval timed out; the plan is cancelled.\n")
            out.flush()
            return ApprovalResult("cancel", active, "approval timed out")
        if answer in ("a", "approve", "y", "yes"):
            return ApprovalResult("approve", active, "; ".join(notes))
        if answer in ("n", "no", "cancel", ""):
            return ApprovalResult("cancel", active, "; ".join(notes))
        if answer in ("r", "replan", "re-plan"):
            hint = input_fn("Re-plan hint (optional): ").strip()
            return ApprovalResult("replan", active, hint)
        if answer in ("e", "edit"):
            if revalidate_fn is None:
                out.write("[planner] Editing is not available in this context.\n")
                continue
            unit_id = input_fn("Unit id to edit: ").strip()
            if active.find(unit_id) is None:
                out.write(f"[planner] No unit with id '{unit_id}'.\n")
                continue
            description = input_fn("New description: ").strip()
            if not description:
                out.write("[planner] Empty description; keep the old one.\n")
                continue
            try:
                candidate = edit_unit(active, unit_id, description)
            except KeyError as exc:
                out.write(f"[planner] {exc}\n")
                continue
            active, errors = revalidate_fn(candidate)
            if errors:
                out.write("[planner] Edit rejected: " + "; ".join(errors) + "\n")
                continue
            notes.append(f"edited {unit_id}")
            continue
        if answer in ("d", "drop"):
            if revalidate_fn is None:
                out.write("[planner] Dropping is not available in this context.\n")
                continue
            unit_id = input_fn("Unit id to drop: ").strip()
            if active.find(unit_id) is None:
                out.write(f"[planner] No unit with id '{unit_id}'.\n")
                continue
            candidate = drop_unit(active, unit_id)
            active, errors = revalidate_fn(candidate)
            if errors:
                out.write("[planner] Drop rejected: " + "; ".join(errors) + "\n")
                continue
            dependents = [unit.id for unit in active.units if unit.blocked]
            if dependents:
                out.write(
                    "[planner] Blocked dependent unit(s): " + ", ".join(dependents) + "\n"
                )
            notes.append(f"dropped {unit_id}")
            continue
        out.write("[planner] Enter a, e, d, r, or n.\n")
    return ApprovalResult("cancel", active, "too many approval attempts")


def active_warnings(
    warnings: tuple[str, ...], plan: Plan, max_files: int | None
) -> str:
    """Return the warning text that must stop `auto` approval."""
    items = list(warnings)
    if max_files is not None and len(plan.files) > max_files:
        items.append(
            f"plan touches {len(plan.files)} files; worker limit is {max_files}"
        )
    if any(unit.blocked for unit in plan.units):
        items.append("a unit depends on a dropped unit")
    return "; ".join(items)


def blocked_units(plan: Plan) -> tuple[PlanUnit, ...]:
    """Return the units marked blocked."""
    return tuple(unit for unit in plan.units if unit.blocked)
