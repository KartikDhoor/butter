"""Actor-tagged audit log reader and planned-task final report (Session 8.10)."""

from __future__ import annotations

import json
from collections import defaultdict
from pathlib import Path
from typing import Any

from butter.planner.executor import PlannedTaskResult
from butter.usage.ledger import UsageLedger


def read_audit_records(
    log_dir: Path,
    *,
    actor: str = "",
    task_id: str = "",
    unit_id: str = "",
) -> list[dict[str, Any]]:
    """Read masked JSONL audit records filtered by actor, task_id, and unit_id."""
    if not log_dir.is_dir():
        return []
    records: list[dict[str, Any]] = []
    actor_f = actor.strip().lower()
    task_f = task_id.strip()
    unit_f = unit_id.strip()
    for path in sorted(log_dir.glob("*.jsonl")):
        try:
            raw_bytes = path.read_bytes()
        except OSError:
            continue
        for line in raw_bytes.split(b"\n"):
            if not line.strip():
                continue
            try:
                item = json.loads(line.decode("utf-8", errors="replace"))
            except json.JSONDecodeError:
                continue
            if not isinstance(item, dict):
                continue
            if actor_f:
                ev_actor = str(item.get("actor", "")).lower()
                if actor_f not in ev_actor:
                    continue
            if task_f and str(item.get("task_id", "")) != task_f:
                continue
            if unit_f and str(item.get("unit_id", "")) != unit_f:
                continue
            records.append(item)
    return records


def format_log_summary(
    records: list[dict[str, Any]], *, last_only: bool = False
) -> str:
    """Format audit records or a per-actor summary for `/log`."""
    if not records:
        return "[log] No matching audit events."
    if last_only:
        by_actor: dict[str, int] = defaultdict(int)
        for rec in records:
            actor = str(rec.get("actor") or "untagged")
            by_actor[actor] += 1
        lines = ["[log] Events by actor:"]
        for actor in sorted(by_actor):
            lines.append(f"  {actor}: {by_actor[actor]}")
        return "\n".join(lines)
    lines = []
    for rec in records[-30:]:
        ts = str(rec.get("t") or rec.get("ts") or "")[:19]
        etype = str(rec.get("type") or "event")
        actor = str(rec.get("actor") or "-")
        task = str(rec.get("task_id") or "-")
        unit = str(rec.get("unit_id") or "-")
        lines.append(f"{ts} [{actor}] {etype} task={task} unit={unit}")
    return "\n".join(lines)


def _fmt_tok(tokens: int) -> str:
    if tokens >= 1000:
        return f"{tokens / 1000.0:.1f}k tok"
    return f"{tokens} tok"


def format_planned_task_report(
    result: PlannedTaskResult,
    *,
    planner_model: str,
    worker_model: str,
    usage_ledger: UsageLedger | None = None,
) -> str:
    """Format the single-line planned task summary matching `UsageLedger` totals."""
    plan_calls = 0
    plan_tok = 0
    rev_calls = result.review_calls
    rev_tok = result.review_tokens
    cloud_cost = result.review_cost_usd + result.escalation_cost_usd

    if usage_ledger is not None:
        events = [e for e in usage_ledger.read_events() if e.task_id == result.task_id]
        if events:
            p_events = [e for e in events if e.actor.startswith("planner")]
            r_events = [e for e in events if e.actor.startswith("reviewer")]
            plan_calls = len(p_events)
            plan_tok = sum(e.tokens for e in p_events)
            rev_calls = len(r_events)
            rev_tok = sum(e.tokens for e in r_events)
            cloud_cost = sum(e.cost_usd for e in events if not e.local)

    wall_min = max(0, round(result.wall_ms / 60000.0))
    total_units = len(result.unit_results)
    parts = [
        f"Planned by {planner_model} ({plan_calls} call, {_fmt_tok(plan_tok)})",
        (
            f"executed by {worker_model} ({total_units} units, "
            f"{result.first_pass_units} first-pass, "
            f"{result.fixed_units} after review fix, {wall_min} min)"
        ),
    ]
    if rev_calls:
        parts.append(
            f"reviewed by {planner_model} ({rev_calls} calls, {_fmt_tok(rev_tok)})"
        )
    parts.append(f"cloud cost ${cloud_cost:.3f}")
    parts.append(f"/undo --task {result.task_id} to revert")
    return " · ".join(parts)
