"""Stage-level budget guard and cost instrumentation (Sessions 8.11 & 8.13)."""

from __future__ import annotations

import csv
import io
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timezone
from statistics import median
from typing import Any, TextIO

from butter.usage.ledger import (
    WARN_RATIO,
    Pricing,
    UsageEvent,
    UsageLedger,
    estimate_cost,
)

VALID_STAGES: tuple[str, ...] = ("plan", "unit", "review", "escalate")


@dataclass(frozen=True)
class BudgetDecision:
    """Result of a pre-call cloud budget check."""

    allowed: bool
    reason: str = ""
    warnings: tuple[str, ...] = ()
    estimated_tokens: int = 0
    estimated_cost_usd: float = 0.0
    unpriced: bool = False


class BudgetGuard:
    """Pre-call and mid-task guard for cloud token and USD caps (Session 8.11)."""

    def __init__(
        self,
        *,
        ledger: UsageLedger | None = None,
        pricing: Mapping[str, Pricing] | None = None,
        max_plan_tokens: int = 0,
        max_task_tokens: int = 0,
        daily_usd_cap: float = 0.0,
        weekly_token_budget: int = 0,
    ) -> None:
        self.ledger = ledger
        self.pricing = dict(pricing or {})
        self.max_plan_tokens = max(0, int(max_plan_tokens))
        self.max_task_tokens = max(0, int(max_task_tokens))
        self.daily_usd_cap = max(0.0, float(daily_usd_cap))
        self.weekly_token_budget = max(0, int(weekly_token_budget))
        self.task_cloud_tokens: int = 0
        self.task_cloud_cost_usd: float = 0.0

    def _pricing_for(self, model: str) -> Pricing | None:
        if self.pricing and model in self.pricing:
            return self.pricing[model]
        if self.ledger is not None:
            return self.ledger.pricing.get(model)
        return None

    def check_pre_call(
        self,
        *,
        stage: str,
        payload_tokens: int,
        max_output_tokens: int,
        model: str,
        local: bool,
        ts: str | None = None,
    ) -> BudgetDecision:
        """Check whether the next call fits within plan, task, daily, and weekly limits."""
        est_tokens = max(0, int(payload_tokens)) + max(0, int(max_output_tokens))
        if local:
            return BudgetDecision(
                allowed=True,
                estimated_tokens=est_tokens,
                estimated_cost_usd=0.0,
                unpriced=False,
            )

        moment = ts or datetime.now(timezone.utc).isoformat()
        price = self._pricing_for(model)
        unpriced = price is None
        est_cost = (
            0.0
            if price is None
            else estimate_cost(
                price,
                input_tokens=max(0, int(payload_tokens)),
                cached_tokens=0,
                output_tokens=max(0, int(max_output_tokens)),
                ts=moment,
                local=False,
            )
        )

        if (
            stage == "plan"
            and self.max_plan_tokens > 0
            and est_tokens > self.max_plan_tokens
        ):
            return BudgetDecision(
                allowed=False,
                reason=(
                    f"estimated plan tokens ({est_tokens}) exceed "
                    f"planner.max_plan_tokens ({self.max_plan_tokens})"
                ),
                estimated_tokens=est_tokens,
                estimated_cost_usd=est_cost,
                unpriced=unpriced,
            )

        projected_task = self.task_cloud_tokens + est_tokens
        if self.max_task_tokens > 0 and projected_task > self.max_task_tokens:
            return BudgetDecision(
                allowed=False,
                reason=(
                    f"task cloud tokens ({projected_task}) would exceed "
                    f"planner.max_task_tokens ({self.max_task_tokens})"
                ),
                estimated_tokens=est_tokens,
                estimated_cost_usd=est_cost,
                unpriced=unpriced,
            )

        today_usd = 0.0
        week_tokens = 0
        if self.ledger is not None:
            today_usd = self.ledger.report(days=1).cost_usd
            week_report = self.ledger.report(days=7)
            week_tokens = week_report.local_tokens + week_report.cloud_tokens

        projected_daily_usd = today_usd + est_cost
        if self.daily_usd_cap > 0.0 and projected_daily_usd > self.daily_usd_cap:
            return BudgetDecision(
                allowed=False,
                reason=(
                    f"daily cloud spend (${projected_daily_usd:.4f}) would exceed "
                    f"usage.daily_usd_cap (${self.daily_usd_cap:.4f})"
                ),
                estimated_tokens=est_tokens,
                estimated_cost_usd=est_cost,
                unpriced=unpriced,
            )

        projected_week = week_tokens + est_tokens
        if self.weekly_token_budget > 0 and projected_week > self.weekly_token_budget:
            return BudgetDecision(
                allowed=False,
                reason=(
                    f"weekly tokens ({projected_week}) would exceed "
                    f"usage.weekly_token_budget ({self.weekly_token_budget})"
                ),
                estimated_tokens=est_tokens,
                estimated_cost_usd=est_cost,
                unpriced=unpriced,
            )

        warnings: list[str] = []
        if (
            self.max_task_tokens > 0
            and projected_task >= self.max_task_tokens * WARN_RATIO
        ):
            warnings.append(
                f"Task cloud tokens at {projected_task}/{self.max_task_tokens} (>=80%)."
            )
        if (
            self.daily_usd_cap > 0.0
            and projected_daily_usd >= self.daily_usd_cap * WARN_RATIO
        ):
            warnings.append(
                f"Daily USD spend at ${projected_daily_usd:.4f}/${self.daily_usd_cap:.4f} (>=80%)."
            )
        if (
            self.weekly_token_budget > 0
            and projected_week >= self.weekly_token_budget * WARN_RATIO
        ):
            warnings.append(
                f"Weekly tokens at {projected_week}/{self.weekly_token_budget} (>=80%)."
            )

        return BudgetDecision(
            allowed=True,
            warnings=tuple(warnings),
            estimated_tokens=est_tokens,
            estimated_cost_usd=est_cost,
            unpriced=unpriced,
        )

    def record_actual(self, *, tokens: int, cost_usd: float, local: bool) -> None:
        """Reconcile actual (or estimated fallback) cloud usage for the current task."""
        if local:
            return
        self.task_cloud_tokens += max(0, int(tokens))
        self.task_cloud_cost_usd += max(0.0, float(cost_usd))

    def weekly_banner_warning(self) -> str | None:
        """Return a startup banner warning if weekly token usage is >= 80%."""
        if self.weekly_token_budget <= 0 or self.ledger is None:
            return None
        status = self.ledger.budget()
        if status.weekly_ratio >= WARN_RATIO:
            return (
                f"weekly token budget at {status.weekly_tokens:,}/"
                f"{status.weekly_budget:,} ({int(status.weekly_ratio * 100)}%)"
            )
        return None


def format_cost_display(cost_usd: float, *, unpriced: bool = False) -> str:
    """Format a USD cost or `'unpriced'` when no pricing entry exists."""
    if unpriced:
        return "unpriced"
    return f"${cost_usd:.4f}"


# -- Session 8.13: stage-level instrumentation -------------------------------


@dataclass(frozen=True)
class StageRow:
    """Aggregated usage metrics for one `(stage, actor)` pair."""

    stage: str
    actor: str
    calls: int
    input_tokens: int
    output_tokens: int
    cached_tokens: int
    cost_usd: float
    wall_ms: int

    @property
    def tokens(self) -> int:
        return self.input_tokens + self.output_tokens

    @property
    def cache_hit_share(self) -> float:
        if self.input_tokens <= 0:
            return 0.0
        return min(1.0, self.cached_tokens / self.input_tokens)


@dataclass(frozen=True)
class TemplateCacheRow:
    """Cache-hit share grouped by prompt template version."""

    template_version: str
    calls: int
    input_tokens: int
    cached_tokens: int

    @property
    def cache_hit_share(self) -> float:
        if self.input_tokens <= 0:
            return 0.0
        return min(1.0, self.cached_tokens / self.input_tokens)


@dataclass(frozen=True)
class TaskVariance:
    """Estimated vs actual cost comparison for one planned task."""

    task_id: str
    estimated_cost_usd: float
    actual_cost_usd: float
    estimated_calls: int
    actual_calls: int
    error_pct: float | None


def aggregate_by_stage(events: Sequence[UsageEvent]) -> list[StageRow]:
    """Aggregate usage events by `(stage, actor)`."""
    buckets: dict[tuple[str, str], list[Any]] = {}
    for event in events:
        stage = event.stage.strip() or "worker"
        actor = event.actor.strip() or "worker"
        key = (stage, actor)
        bucket = buckets.setdefault(key, [0, 0, 0, 0, 0.0, 0])
        bucket[0] += 1
        bucket[1] += int(event.input_tokens)
        bucket[2] += int(event.output_tokens)
        bucket[3] += int(event.cached_tokens)
        bucket[4] += float(event.cost_usd)
        bucket[5] += int(event.wall_ms)

    rows = [
        StageRow(
            stage=stage,
            actor=actor,
            calls=vals[0],
            input_tokens=vals[1],
            output_tokens=vals[2],
            cached_tokens=vals[3],
            cost_usd=round(vals[4], 6),
            wall_ms=vals[5],
        )
        for (stage, actor), vals in buckets.items()
    ]
    rows.sort(key=lambda r: (r.stage, r.actor))
    return rows


def aggregate_by_template_version(
    events: Sequence[UsageEvent],
) -> list[TemplateCacheRow]:
    """Aggregate cache-hit share per `prompt_template_version`."""
    buckets: dict[str, list[int]] = {}
    for event in events:
        ver = event.template_version.strip()
        if not ver:
            continue
        bucket = buckets.setdefault(ver, [0, 0, 0])
        bucket[0] += 1
        bucket[1] += int(event.input_tokens)
        bucket[2] += int(event.cached_tokens)
    rows = [
        TemplateCacheRow(
            template_version=ver,
            calls=vals[0],
            input_tokens=vals[1],
            cached_tokens=vals[2],
        )
        for ver, vals in buckets.items()
    ]
    rows.sort(key=lambda r: r.template_version)
    return rows


def compute_task_variance(events: Sequence[UsageEvent]) -> list[TaskVariance]:
    """Compute estimated vs actual cost variance per `task_id`."""
    by_task: dict[str, dict[str, Any]] = {}
    for event in events:
        tid = event.task_id.strip()
        if not tid:
            continue
        entry = by_task.setdefault(
            tid, {"est_cost": 0.0, "act_cost": 0.0, "est_calls": 0, "act_calls": 0}
        )
        if event.estimated:
            entry["est_cost"] += float(event.cost_usd)
            entry["est_calls"] += 1
        else:
            entry["act_cost"] += float(event.cost_usd)
            entry["act_calls"] += 1

    out: list[TaskVariance] = []
    for tid in sorted(by_task):
        entry = by_task[tid]
        est_c = round(entry["est_cost"], 6)
        act_c = round(entry["act_cost"], 6)
        err: float | None = None
        if entry["est_calls"] > 0 and entry["act_calls"] > 0 and act_c > 0.0:
            err = round(abs(est_c - act_c) / act_c * 100.0, 2)
        elif entry["est_calls"] > 0 and entry["act_calls"] > 0 and est_c == 0.0:
            err = 0.0
        out.append(
            TaskVariance(
                task_id=tid,
                estimated_cost_usd=est_c,
                actual_cost_usd=act_c,
                estimated_calls=entry["est_calls"],
                actual_calls=entry["act_calls"],
                error_pct=err,
            )
        )
    return out


def median_variance_error_pct(variances: Sequence[TaskVariance]) -> float | None:
    """Return median percent error across tasks that have both estimated and actual."""
    errors = [v.error_pct for v in variances if v.error_pct is not None]
    if not errors:
        return None
    return round(float(median(errors)), 2)


def format_stage_usage_report(
    today_rows: Sequence[StageRow],
    week_rows: Sequence[StageRow],
    template_rows: Sequence[TemplateCacheRow] = (),
) -> str:
    """Format `/usage --by-stage` across today, last 7 days, and template versions."""
    lines: list[str] = ["Usage by stage — today:"]
    lines.extend(_format_stage_rows(today_rows))
    lines.append("")
    lines.append("Usage by stage — last 7 days:")
    lines.extend(_format_stage_rows(week_rows))
    if template_rows:
        lines.append("")
        lines.append("Prompt template cache-hit share:")
        for row in template_rows:
            pct = row.cache_hit_share * 100.0
            lines.append(
                f"  {row.template_version}: {row.calls} calls · "
                f"cached {row.cached_tokens:,}/{row.input_tokens:,} ({pct:.1f}%)"
            )
    return "\n".join(lines)


def _format_stage_rows(rows: Sequence[StageRow]) -> list[str]:
    if not rows:
        return ["  (none)"]
    out: list[str] = []
    for row in rows:
        secs = row.wall_ms / 1000.0
        out.append(
            f"  {row.stage:<9} {row.actor:<14} calls={row.calls} "
            f"in={row.input_tokens:,} out={row.output_tokens:,} "
            f"cached={row.cached_tokens:,} cost=${row.cost_usd:.4f} "
            f"wall={secs:.1f}s"
        )
    return out


def format_variance_report(variances: Sequence[TaskVariance]) -> str:
    """Format estimated vs actual variance per task and median error."""
    if not variances:
        return "Variance report: no task usage events recorded."
    lines = ["Variance report (estimated vs actual):"]
    for v in variances:
        err_txt = "n/a" if v.error_pct is None else f"{v.error_pct:.1f}%"
        lines.append(
            f"  {v.task_id}: est=${v.estimated_cost_usd:.4f} ({v.estimated_calls}) · "
            f"act=${v.actual_cost_usd:.4f} ({v.actual_calls}) · err={err_txt}"
        )
    med = median_variance_error_pct(variances)
    if med is not None:
        flag = " [HIGH >30%]" if med > 30.0 else ""
        lines.append(f"  Median error: {med:.1f}%{flag}")
    return "\n".join(lines)


def format_break_even_line(
    cloud_cost_usd: float, solo_minutes_replaced: float | None
) -> str:
    """Format the break-even comparison line for a planned task report."""
    if solo_minutes_replaced is None:
        return f"Break-even: cloud ${cloud_cost_usd:.4f} (no solo baseline recorded)"
    return (
        f"Break-even: cloud ${cloud_cost_usd:.4f} vs "
        f"{solo_minutes_replaced:.1f} min local worker time replaced"
    )


def export_stage_csv(events: Sequence[UsageEvent], output: TextIO) -> int:
    """Write stage-instrumented usage events as CSV and return row count."""
    writer = csv.writer(output)
    writer.writerow(
        [
            "ts",
            "session",
            "task_id",
            "unit_id",
            "stage",
            "actor",
            "provider",
            "model",
            "input_tokens",
            "output_tokens",
            "cached_tokens",
            "wall_ms",
            "local",
            "cost_usd",
            "estimated",
            "peak",
            "template_version",
        ]
    )
    count = 0
    for ev in events:
        writer.writerow(
            [
                ev.ts,
                ev.session,
                ev.task_id,
                ev.unit_id or "",
                ev.stage or "worker",
                ev.actor,
                ev.provider,
                ev.model,
                ev.input_tokens,
                ev.output_tokens,
                ev.cached_tokens,
                ev.wall_ms,
                int(ev.local),
                f"{ev.cost_usd:.6f}",
                int(ev.estimated),
                int(ev.peak),
                ev.template_version,
            ]
        )
        count += 1
    return count


def stage_csv_text(events: Sequence[UsageEvent]) -> str:
    """Return stage CSV as a string."""
    buf = io.StringIO()
    export_stage_csv(events, buf)
    return buf.getvalue()


def format_web_usage_report(events: Sequence[UsageEvent]) -> str:
    """Format `/usage --web` summarizing web events by backend/provider (8.24)."""
    web_events = [
        ev
        for ev in events
        if ev.stage.strip() == "web" or ev.actor.strip() == "web"
    ]
    if not web_events:
        return "Web usage: no web search events recorded."
    buckets: dict[str, list[Any]] = {}
    for ev in web_events:
        key = ev.provider.strip() or ev.model.strip() or "web"
        b = buckets.setdefault(key, [0, 0, 0, 0.0, 0])
        b[0] += 1
        b[1] += int(ev.input_tokens)
        b[2] += int(ev.output_tokens)
        b[3] += float(ev.cost_usd)
        b[4] += int(ev.wall_ms)
    lines = ["Web usage by backend:"]
    for backend in sorted(buckets):
        calls, inp, out_t, fee, wall = buckets[backend]
        lines.append(
            f"  {backend:<14} queries={calls} in={inp:,} out={out_t:,} "
            f"fee=${fee:.4f} wall={wall / 1000.0:.1f}s"
        )
    return "\n".join(lines)
