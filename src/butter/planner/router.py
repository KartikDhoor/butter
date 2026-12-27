"""Mechanical routing for `auto` planner mode and peak-hour checks (Session 8.12)."""

from __future__ import annotations

import re
import sys
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, time, timedelta, timezone, tzinfo
from typing import Any, TextIO

from butter.usage.ledger import _parse_window

_FILE_TOKEN_RE = re.compile(
    r"""(?<![\w./\\-])(?:[\w.-]+[/\\])+[\w.-]+|(?<![\w./\\-])[\w.-]+\.(?:py|pyi|js|ts|tsx|jsx|json|toml|yaml|yml|md|txt|rs|go|java|c|cpp|h|hpp|css|html|sql|sh|ps1|bat)(?![\w./-])""",
    re.IGNORECASE,
)

_RENAME_UPDATE_RE = re.compile(r"\brename\b.*\band\s+update\b", re.IGNORECASE)
_MULTI_FILE_CUES: tuple[str, ...] = (
    "refactor across",
    "add field and propagate",
    "across all files",
    "across multiple files",
    "across files",
    "in all files",
)


@dataclass(frozen=True)
class RoutingDecision:
    """Result of mechanical task routing."""

    route: str  # "planner" | "worker"
    reason: str
    named_files: tuple[str, ...] = ()

    @property
    def use_planner(self) -> bool:
        """Return True when routed to the planner."""
        return self.route == "planner"


def extract_named_files(task: str) -> tuple[str, ...]:
    """Return deduplicated file-like paths mentioned in `task`."""
    seen: list[str] = []
    for match in _FILE_TOKEN_RE.finditer(task or ""):
        token = match.group(0).strip(".,:;\"'`()[]")
        if token and token not in seen:
            seen.append(token)
    return tuple(seen)


def route_task(
    task: str,
    *,
    mode: str = "auto",
    prior_worker_failed: bool = False,
) -> RoutingDecision:
    """Route a task to `'planner'` or `'worker'` using mechanical rules only."""
    normalized_mode = (mode or "off").strip().lower()
    named = extract_named_files(task)
    if normalized_mode == "off":
        return RoutingDecision(route="worker", reason="mode: off", named_files=named)
    if normalized_mode == "always":
        return RoutingDecision(route="planner", reason="mode: always", named_files=named)

    if len(named) >= 2:
        return RoutingDecision(
            route="planner",
            reason=f"multi-file: {len(named)} paths named",
            named_files=named,
        )

    lowered = (task or "").lower()
    for cue in _MULTI_FILE_CUES:
        if cue in lowered:
            return RoutingDecision(
                route="planner",
                reason=f"multi-file cue: {cue}",
                named_files=named,
            )
    if _RENAME_UPDATE_RE.search(task or ""):
        return RoutingDecision(
            route="planner",
            reason="multi-file cue: rename ... and update",
            named_files=named,
        )
    if prior_worker_failed and "continue with a broader scope" in lowered:
        return RoutingDecision(
            route="planner",
            reason="escalation cue: broader scope after worker failure",
            named_files=named,
        )
    return RoutingDecision(
        route="worker",
        reason="single-file or local task",
        named_files=named,
    )


def record_routing_outcome(
    audit_logger: Any,
    *,
    task_id: str,
    decision: RoutingDecision,
    succeeded: bool,
    wasted_turns: int = 0,
) -> None:
    """Log one routing decision and its observed outcome for accuracy analysis."""
    if audit_logger is None:
        return
    audit_logger.log_event(
        "routing_outcome",
        {
            "task_id": task_id,
            "route": decision.route,
            "reason": decision.reason,
            "named_files": list(decision.named_files),
            "succeeded": bool(succeeded),
            "wasted_turns": max(0, int(wasted_turns)),
        },
    )


def is_peak_now(peak_hours: str, *, now: datetime | None = None) -> bool:
    """Return True when `now` (default UTC now) falls inside `peak_hours` UTC."""
    window = _parse_window(peak_hours)
    if window is None:
        return False
    moment = now or datetime.now(timezone.utc)
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    utc_now = moment.astimezone(timezone.utc)
    minutes = utc_now.hour * 60 + utc_now.minute
    start, end = window
    if start == end:
        return True
    if start < end:
        return start <= minutes < end
    return minutes >= start or minutes < end


def next_off_peak_local(
    peak_hours: str,
    *,
    now: datetime | None = None,
    tz: tzinfo | None = None,
) -> datetime | None:
    """Return the next off-peak start time converted to `tz` (or local tz)."""
    parsed = _parse_window(peak_hours)
    if parsed is None:
        return None
    start_min, end_min = parsed
    moment = now or datetime.now(timezone.utc)
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    utc_now = moment.astimezone(timezone.utc)
    end_hour, end_minute = divmod(end_min, 60)
    candidate_utc = datetime.combine(
        utc_now.date(),
        time(end_hour, end_minute),
        tzinfo=timezone.utc,
    )
    if start_min <= end_min:
        # Peak is same-day [start, end); off-peak starts at end_min today or tomorrow.
        if utc_now >= candidate_utc:
            candidate_utc += timedelta(days=1)
    else:
        # Peak wraps midnight [start, 24:00) U [00:00, end).
        if not is_peak_now(peak_hours, now=utc_now):
            return utc_now.astimezone(tz) if tz is not None else utc_now.astimezone()
        if utc_now >= candidate_utc:
            candidate_utc += timedelta(days=1)
    return candidate_utc.astimezone(tz) if tz is not None else candidate_utc.astimezone()


def confirm_peak_pricing(
    peak_hours: str,
    *,
    warn_peak: bool = True,
    now: datetime | None = None,
    input_fn: Callable[[str], str] = input,
    output: TextIO | None = None,
) -> bool:
    """Prompt the user when a cloud call is inside peak pricing hours."""
    if not warn_peak or not is_peak_now(peak_hours, now=now):
        return True
    out = output if output is not None else sys.stdout
    off_peak = next_off_peak_local(peak_hours, now=now)
    if off_peak is not None:
        out.write(
            f"[planner] Next off-peak start (local): {off_peak.strftime('%Y-%m-%d %H:%M %Z')}\n"
        )
        out.flush()
    answer = input_fn("cloud pricing is at peak; continue? (y/n/later): ").strip().lower()
    return answer in ("y", "yes")
