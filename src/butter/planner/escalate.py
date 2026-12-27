"""Stuck-unit escalation using the failure ledger (Session 8.9).

Builds an outbound-guarded escalation payload (capped at 2,000 tokens) with
the stuck unit, last error class and message, ladder steps tried, nearest
region, and unit outline, then asks the planner once for a corrected unit.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from butter.permissions.guard import WorkspaceGuard
from butter.planner.outbound import OutboundPayload, OutboundSection, build_outbound
from butter.planner.prompts import outlines_block
from butter.planner.provider import (
    BudgetExceededError,
    PlannerCallError,
    PlannerGateway,
)
from butter.planner.schema import PlanUnit, _strip_fences, validate_plan
from butter.providers.base import ProviderError

MAX_ESCALATION_TOKENS = 2000
ESCALATION_SYSTEM_PROMPT = (
    "A local worker unit got stuck. Return JSON only with a corrected single unit: "
    '{"id":"<unit_id>","files":["<relpath>"],"description":"<clear imperative step>",'
    '"depends_on":[]}. Keep all paths workspace-relative and within the file limit.'
)


@dataclass(frozen=True)
class EscalationResult:
    """Result of escalating one stuck unit."""

    status: str  # "corrected" | "failed" | "skipped"
    error_class: str
    corrected_unit: PlanUnit | None = None
    message: str = ""
    calls: int = 0
    tokens: int = 0
    cost_usd: float = 0.0


def build_escalation_payload(
    workspace_root: str | Path,
    unit: PlanUnit,
    *,
    error_class: str,
    last_error: str,
    ladder_steps: tuple[str, ...] = (),
    nearest_region: str = "",
    extra_secrets: tuple[str, ...] = (),
    max_tokens: int = MAX_ESCALATION_TOKENS,
) -> OutboundPayload:
    """Build the outbound-guarded escalation payload capped at `max_tokens`."""
    root = Path(workspace_root).resolve()
    summary_lines = [
        f"Stuck unit: {unit.id}",
        f"Target files: {', '.join(unit.files)}",
        f"Unit description: {unit.description}",
        f"Last error class: {error_class or 'UNKNOWN'}",
        f"Last error message: {last_error.strip() or '(none)'}",
        f"Ladder steps tried: {', '.join(ladder_steps) if ladder_steps else 'none'}",
    ]
    sections: list[OutboundSection] = [
        OutboundSection(
            name="failure",
            text="\n".join(summary_lines),
            files=unit.files,
            trim=False,
        )
    ]
    if nearest_region.strip():
        sections.append(
            OutboundSection(
                name="nearest_region",
                text="Nearest region:\n" + nearest_region.strip(),
                files=unit.files,
                trim=True,
            )
        )
    outline = outlines_block(root, unit.files) if unit.files else ""
    if outline:
        sections.append(
            OutboundSection(
                name="outlines",
                text=outline,
                files=unit.files,
                trim=True,
            )
        )
    return build_outbound(
        root,
        "escalate",
        ESCALATION_SYSTEM_PROMPT,
        tuple(sections),
        max_tokens=max_tokens,
        extra_secrets=extra_secrets,
        trim_order=("outlines", "nearest_region"),
    )


def parse_corrected_unit(
    raw_text: str,
    guard: WorkspaceGuard,
    *,
    fallback_unit: PlanUnit,
    max_files_per_unit: int = 1,
) -> PlanUnit:
    """Parse and mechanically validate a corrected unit JSON payload."""
    cleaned = _strip_fences(raw_text)
    data = json.loads(cleaned)
    if not isinstance(data, dict):
        raise ValueError("Escalation response must be a JSON object.")
    # Allow either a standalone unit dict or {"units": [unit]}
    if "units" in data and isinstance(data["units"], list) and data["units"]:
        candidate = dict(data["units"][0])
    else:
        candidate = dict(data)
    candidate.setdefault("id", fallback_unit.id)
    candidate.setdefault("type", fallback_unit.type)
    candidate.setdefault("depends_on", list(fallback_unit.depends_on))
    plan = validate_plan(
        {
            "task": f"Recover {fallback_unit.id}",
            "context_notes": "",
            "units": [candidate],
        },
        guard,
        max_files_per_unit=max_files_per_unit,
    )
    return plan.units[0]


def escalate_stuck_unit(
    workspace_root: str | Path,
    gateway: PlannerGateway,
    unit: PlanUnit,
    *,
    error_class: str,
    last_error: str,
    ladder_steps: tuple[str, ...] = (),
    nearest_region: str = "",
    guard: WorkspaceGuard | None = None,
    max_files_per_unit: int = 1,
    extra_secrets: tuple[str, ...] = (),
    audit_logger: Any = None,
    task_id: str = "",
) -> EscalationResult:
    """Escalate one stuck unit to the planner once and validate its replacement."""
    root = Path(workspace_root).resolve()
    active_guard = guard or WorkspaceGuard(root)
    try:
        payload = build_escalation_payload(
            root,
            unit,
            error_class=error_class,
            last_error=last_error,
            ladder_steps=ladder_steps,
            nearest_region=nearest_region,
            extra_secrets=extra_secrets,
        )
        response = gateway.complete(payload, stage="escalate")
    except BudgetExceededError:
        raise
    except (PlannerCallError, ProviderError, ValueError) as exc:
        return EscalationResult(
            status="skipped",
            error_class=error_class or "UNKNOWN",
            message=str(exc),
        )

    calls = 1
    tokens = response.prompt_tokens + response.completion_tokens
    cost = float(getattr(response, "cost_usd", 0.0))
    try:
        corrected = parse_corrected_unit(
            response.text,
            active_guard,
            fallback_unit=unit,
            max_files_per_unit=max_files_per_unit,
        )
    except Exception as exc:
        return EscalationResult(
            status="failed",
            error_class=error_class or "UNKNOWN",
            message=f"Invalid escalation unit: {exc}",
            calls=calls,
            tokens=tokens,
            cost_usd=cost,
        )

    if audit_logger is not None:
        audit_logger.log_event(
            "planner_escalation",
            {
                "task_id": task_id,
                "unit_id": unit.id,
                "error_class": error_class or "UNKNOWN",
                "payload_sha256": response.payload_sha256,
            },
            actor="planner-model",
            task_id=task_id,
            unit_id=unit.id,
            stage="escalate",
        )
    return EscalationResult(
        status="corrected",
        error_class=error_class or "UNKNOWN",
        corrected_unit=corrected,
        calls=calls,
        tokens=tokens,
        cost_usd=cost,
    )
