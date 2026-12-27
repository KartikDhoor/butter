"""Executor loop for planned tasks (Sessions 8.7-8.10).

Runs one unit at a time in dependency order through the existing `Agent` loop,
keeps each unit prompt under 60% of the worker window, shares one `task_id`
across all units for `/undo --task`, and supports escalation + review + resume.
"""

from __future__ import annotations

import sys
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any, TextIO

from butter.agent.prompts import estimate_tokens
from butter.core import wrap_untrusted
from butter.planner.escalate import EscalationResult, escalate_stuck_unit
from butter.planner.prompts import outlines_block
from butter.planner.provider import BudgetExceededError, PlannerGateway
from butter.planner.review import ReviewOutcome, collect_unit_diff, run_review_pass
from butter.planner.schema import Plan, PlanUnit

MAX_UNIT_WINDOW_SHARE = 0.60


@dataclass(frozen=True)
class UnitExecutionResult:
    """Outcome of executing one planned unit."""

    unit_id: str
    status: str  # "done" | "stuck" | "blocked" | "cancelled" | "failed"
    turns: int = 0
    tool_calls: int = 0
    escalated: bool = False
    recovered: bool = False
    review_status: str = "off"
    review_rounds: int = 0
    message: str = ""


@dataclass(frozen=True)
class PlannedTaskResult:
    """Aggregated outcome of a planned multi-unit execution."""

    task_id: str
    status: str  # "done" | "blocked" | "stuck" | "cancelled"
    unit_results: tuple[UnitExecutionResult, ...]
    escalations_by_class: dict[str, int]
    review_calls: int = 0
    review_tokens: int = 0
    review_cost_usd: float = 0.0
    escalation_calls: int = 0
    escalation_tokens: int = 0
    escalation_cost_usd: float = 0.0
    wall_ms: int = 0
    first_pass_units: int = 0
    fixed_units: int = 0
    budget_fallback_reason: str = ""


def order_units_by_dependency(units: tuple[PlanUnit, ...]) -> tuple[PlanUnit, ...]:
    """Return units ordered so every dependency appears before its dependents."""
    by_id = {u.id: u for u in units}
    ordered: list[PlanUnit] = []
    visited: set[str] = set()

    def _visit(unit: PlanUnit) -> None:
        if unit.id in visited:
            return
        visited.add(unit.id)
        for dep_id in unit.depends_on:
            dep = by_id.get(dep_id)
            if dep is not None:
                _visit(dep)
        ordered.append(unit)

    for u in units:
        _visit(u)
    return tuple(ordered)


def build_unit_worker_prompt(
    workspace_root: Path,
    unit: PlanUnit,
    *,
    goal: str,
    window_tokens: int,
    extra_instructions: str = "",
) -> tuple[str, int]:
    """Build a unit prompt wrapped as untrusted data and capped under 60% of window."""
    budget_tokens = max(256, int(window_tokens * MAX_UNIT_WINDOW_SHARE))
    lines = [
        f"Goal: {goal}",
        f"Unit: {unit.id}",
        f"Target files: {', '.join(unit.files)}",
        f"Instructions: {unit.description}",
    ]
    if extra_instructions.strip():
        lines.append(f"Follow-up instructions: {extra_instructions.strip()}")
    base = wrap_untrusted("planner", f"unit:{unit.id}", "\n".join(lines))
    outline = outlines_block(workspace_root, unit.files) if unit.files else ""
    if outline:
        candidate = f"{base}\n\nTarget file outline:\n{outline}"
        if estimate_tokens(candidate) <= budget_tokens:
            return candidate, estimate_tokens(candidate)
    # Trim base description if even without outline it exceeds 60% of window
    tok = estimate_tokens(base)
    if tok > budget_tokens:
        char_cap = max(128, int(len(base) * (budget_tokens / max(1, tok))) - 32)
        base = base[:char_cap]
        tok = estimate_tokens(base)
        while tok > budget_tokens and len(base) > 64:
            base = base[: int(len(base) * 0.9)]
            tok = estimate_tokens(base)
    return base, tok


class PlannedTaskExecutor:
    """Executes an approved `Plan` unit-by-unit through `Agent`."""

    def __init__(
        self,
        agent: Any,
        *,
        gateway: PlannerGateway | None = None,
        review_mode: str = "off",
        review_before_apply: bool = False,
        extra_secrets: tuple[str, ...] = (),
        input_fn: Callable[[str], str] = input,
        output: TextIO | None = None,
        max_files_per_unit: int = 1,
    ) -> None:
        self.agent = agent
        self.gateway = gateway
        self.review_mode = review_mode
        self.review_before_apply = review_before_apply
        self.extra_secrets = extra_secrets
        self.input_fn = input_fn
        self.output = output if output is not None else sys.stdout
        self.max_files_per_unit = max_files_per_unit

    def execute(
        self,
        plan: Plan,
        *,
        task_id: str,
        cancel_event: threading.Event | None = None,
        completed_units: set[str] | None = None,
    ) -> PlannedTaskResult:
        """Execute `plan` unit by unit under one shared `task_id`."""
        started = time.perf_counter()
        ws = Path(self.agent.workspace_root).resolve()
        ordered = order_units_by_dependency(plan.units)
        done_ids: set[str] = set(completed_units or ())
        failed_ids: set[str] = set()
        results: list[UnitExecutionResult] = []
        escalations_by_class: dict[str, int] = {}
        review_calls = 0
        review_tokens = 0
        review_cost = 0.0
        esc_calls = 0
        esc_tokens = 0
        esc_cost = 0.0
        first_pass = 0
        fixed_units = 0
        overall_status = "done"
        solo_fallback = False
        budget_reason = ""

        def _trip_budget(exc: BudgetExceededError) -> None:
            nonlocal solo_fallback, budget_reason
            if not solo_fallback:
                solo_fallback = True
                budget_reason = str(exc)
                self.output.write(
                    f"[planner] Budget limit reached ({budget_reason}); "
                    "skipping remaining reviews and continuing solo.\n"
                )
                self.output.flush()

        checklist = getattr(self.agent, "checklist", None)
        if checklist is not None:
            checklist.begin_plan(task_id, plan.task)
            for u in ordered:
                checklist.add_unit(u.id, u.files, u.description)
                if u.id in done_ids:
                    checklist.complete_unit(u.id, status="done")

        try:
            for unit in ordered:
                if unit.id in done_ids:
                    continue
                if cancel_event is not None and cancel_event.is_set():
                    overall_status = "cancelled"
                    results.append(
                        UnitExecutionResult(
                            unit_id=unit.id,
                            status="cancelled",
                            message="Cancelled; use '/plan resume' to continue.",
                        )
                    )
                    break

                blocked_deps = [d for d in unit.depends_on if d in failed_ids]
                if blocked_deps:
                    failed_ids.add(unit.id)
                    if checklist is not None:
                        checklist.complete_unit(unit.id, status="blocked")
                    overall_status = "blocked"
                    results.append(
                        UnitExecutionResult(
                            unit_id=unit.id,
                            status="blocked",
                            message=f"Blocked by failed dependency: {', '.join(blocked_deps)}",
                        )
                    )
                    continue

                active_unit = unit
                worker_prompt, _ = build_unit_worker_prompt(
                    ws,
                    active_unit,
                    goal=plan.task,
                    window_tokens=int(self.agent.config.context_window_tokens),
                )
                try:
                    res = self.agent.run(
                        worker_prompt,
                        reset=True,
                        cancel_event=cancel_event,
                        task_id=task_id,
                        unit_id=active_unit.id,
                        manage_plan_lifecycle=False,
                    )
                except KeyboardInterrupt:
                    if checklist is not None:
                        checklist.complete_unit(unit.id, status="pending")
                    overall_status = "cancelled"
                    results.append(
                        UnitExecutionResult(
                            unit_id=unit.id,
                            status="cancelled",
                            message="Interrupted; use '/plan resume' to continue.",
                        )
                    )
                    break

                turns = int(getattr(res, "turns", 0))
                calls = int(getattr(res, "tool_calls_count", 0))
                escalated = False
                recovered = False

                if res.finish_reason == "cancelled":
                    overall_status = "cancelled"
                    results.append(
                        UnitExecutionResult(
                            unit_id=unit.id,
                            status="cancelled",
                            turns=turns,
                            tool_calls=calls,
                            message="Cancelled; use '/plan resume' to continue.",
                        )
                    )
                    break

                if (
                    res.finish_reason != "done"
                    and self.gateway is not None
                    and not solo_fallback
                ):
                    escalated = True
                    err_class = "UNKNOWN"
                    last_err = str(getattr(res, "text", ""))
                    try:
                        esc_res: EscalationResult = escalate_stuck_unit(
                            ws,
                            self.gateway,
                            active_unit,
                            error_class=err_class,
                            last_error=last_err,
                            max_files_per_unit=self.max_files_per_unit,
                            extra_secrets=self.extra_secrets,
                            audit_logger=getattr(self.agent, "audit_logger", None),
                            task_id=task_id,
                        )
                    except BudgetExceededError as exc:
                        _trip_budget(exc)
                        esc_res = EscalationResult(
                            status="skipped",
                            error_class=err_class,
                            message=str(exc),
                        )
                    esc_calls += esc_res.calls
                    esc_tokens += esc_res.tokens
                    esc_cost += esc_res.cost_usd
                    escalations_by_class[esc_res.error_class] = (
                        escalations_by_class.get(esc_res.error_class, 0) + 1
                    )
                    if esc_res.status == "corrected" and esc_res.corrected_unit is not None:
                        active_unit = esc_res.corrected_unit
                        retry_prompt, _ = build_unit_worker_prompt(
                            ws,
                            active_unit,
                            goal=plan.task,
                            window_tokens=int(self.agent.config.context_window_tokens),
                        )
                        res = self.agent.run(
                            retry_prompt,
                            reset=True,
                            cancel_event=cancel_event,
                            task_id=task_id,
                            unit_id=active_unit.id,
                            manage_plan_lifecycle=False,
                        )
                        turns += int(getattr(res, "turns", 0))
                        calls += int(getattr(res, "tool_calls_count", 0))
                        recovered = res.finish_reason == "done"

                if res.finish_reason != "done":
                    failed_ids.add(unit.id)
                    if checklist is not None:
                        checklist.complete_unit(unit.id, status="stuck")
                    overall_status = "stuck"
                    results.append(
                        UnitExecutionResult(
                            unit_id=unit.id,
                            status="stuck",
                            turns=turns,
                            tool_calls=calls,
                            escalated=escalated,
                            recovered=False,
                            message=str(getattr(res, "text", "")),
                        )
                    )
                    continue

                unit_review = ReviewOutcome(status="off")
                if (
                    self.review_mode == "unit"
                    and self.gateway is not None
                    and not solo_fallback
                ):
                    backup_store = getattr(self.agent, "backup_store", None)

                    def _diff_for_unit(
                        target_unit: PlanUnit = active_unit,
                        store: Any = backup_store,
                    ) -> str:
                        return collect_unit_diff(
                            ws, store, task_id, files=target_unit.files
                        )

                    def _fix_unit(
                        instructions: str,
                        _round: int,
                        target_unit: PlanUnit = active_unit,
                    ) -> bool:
                        fix_prompt, _ = build_unit_worker_prompt(
                            ws,
                            target_unit,
                            goal=plan.task,
                            window_tokens=int(
                                self.agent.config.context_window_tokens
                            ),
                            extra_instructions=instructions,
                        )
                        fix_res = self.agent.run(
                            fix_prompt,
                            reset=True,
                            cancel_event=cancel_event,
                            task_id=task_id,
                            unit_id=target_unit.id,
                            manage_plan_lifecycle=False,
                        )
                        return bool(fix_res.finish_reason == "done")

                    try:
                        unit_review = run_review_pass(
                            ws,
                            self.gateway,
                            active_unit,
                            _diff_for_unit,
                            _fix_unit,
                            extra_secrets=self.extra_secrets,
                            input_fn=self.input_fn,
                            output=self.output,
                            unit_id=active_unit.id,
                        )
                        review_calls += unit_review.calls
                        review_tokens += unit_review.tokens
                        review_cost += unit_review.cost_usd
                    except BudgetExceededError as exc:
                        _trip_budget(exc)
                        unit_review = ReviewOutcome(status="skipped", message=str(exc))

                done_ids.add(unit.id)
                if checklist is not None:
                    checklist.complete_unit(unit.id, status="done")
                if unit_review.status == "fixed":
                    fixed_units += 1
                else:
                    first_pass += 1
                results.append(
                    UnitExecutionResult(
                        unit_id=unit.id,
                        status="done",
                        turns=turns,
                        tool_calls=calls,
                        escalated=escalated,
                        recovered=recovered,
                        review_status=unit_review.status,
                        review_rounds=unit_review.rounds,
                    )
                )

            if (
                overall_status == "done"
                and self.review_mode == "final"
                and self.gateway is not None
                and not solo_fallback
            ):
                backup_store = getattr(self.agent, "backup_store", None)
                try:
                    final_review = run_review_pass(
                        ws,
                        self.gateway,
                        None,
                        lambda: collect_unit_diff(ws, backup_store, task_id),
                        None,
                        extra_secrets=self.extra_secrets,
                        input_fn=self.input_fn,
                        output=self.output,
                    )
                    review_calls += final_review.calls
                    review_tokens += final_review.tokens
                    review_cost += final_review.cost_usd
                except BudgetExceededError as exc:
                    _trip_budget(exc)
        finally:
            if overall_status in ("done", "stuck", "blocked") and checklist is not None:
                checklist.end_task()

        wall_ms = int((time.perf_counter() - started) * 1000)
        return PlannedTaskResult(
            task_id=task_id,
            status=overall_status,
            unit_results=tuple(results),
            escalations_by_class=escalations_by_class,
            review_calls=review_calls,
            review_tokens=review_tokens,
            review_cost_usd=review_cost,
            escalation_calls=esc_calls,
            escalation_tokens=esc_tokens,
            escalation_cost_usd=esc_cost,
            wall_ms=wall_ms,
            first_pass_units=first_pass,
            fixed_units=fixed_units,
            budget_fallback_reason=budget_reason,
        )
