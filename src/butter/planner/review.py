"""Reviewer pass for planned task diffs (Session 8.8).

The reviewer sees only the unit, the unified diff, and the relevant outline,
passed through `build_outbound()`. It never edits files and its approval never
bypasses worker permission prompts.
"""

from __future__ import annotations

import difflib
import json
import sys
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any, TextIO

from butter.agent.prompts import estimate_tokens
from butter.planner.outbound import OutboundPayload, OutboundSection, build_outbound
from butter.planner.prompts import outlines_block
from butter.planner.provider import (
    BudgetExceededError,
    PlannerCallError,
    PlannerGateway,
)
from butter.planner.schema import PlanUnit
from butter.providers.base import ProviderError

MAX_REVIEW_DIFF_TOKENS = 2000
MAX_FIX_INSTRUCTIONS_TOKENS = 150
MAX_REVIEW_ROUNDS = 2
REVIEW_SYSTEM_PROMPT = (
    "You are a strict code reviewer. Inspect the unit, diff, and outline. "
    "Respond with JSON only: either "
    '{"decision":"approve"} '
    "or "
    '{"decision":"fix","instructions":"<at most 150 tokens>"}. '
    "Do not write prose outside JSON."
)


@dataclass(frozen=True)
class ReviewDecision:
    """Validated reviewer response."""

    decision: str  # "approve" | "fix"
    instructions: str = ""
    tokens: int = 0


@dataclass(frozen=True)
class ReviewOutcome:
    """Outcome of reviewing one unit or combined diff."""

    status: str  # "approved" | "fixed" | "escalated" | "skipped" | "off"
    rounds: int = 0
    instructions: str = ""
    message: str = ""
    calls: int = 0
    tokens: int = 0
    cost_usd: float = 0.0


def parse_review_decision(raw_text: str) -> ReviewDecision:
    """Parse and strictly validate a reviewer JSON decision."""
    text = raw_text.strip()
    if text.startswith("```"):
        lines = text.splitlines()
        if len(lines) >= 2 and lines[0].startswith("```"):
            lines = lines[1:]
        if lines and lines[-1].strip() == "```":
            lines = lines[:-1]
        text = "\n".join(lines).strip()
    try:
        data = json.loads(text)
    except json.JSONDecodeError as exc:
        raise ValueError(f"Reviewer returned non-JSON output: {exc}") from exc
    if not isinstance(data, dict):
        raise ValueError("Reviewer response must be a JSON object.")
    decision = str(data.get("decision", "")).strip().lower()
    if decision not in ("approve", "fix"):
        raise ValueError(
            f"Reviewer decision must be 'approve' or 'fix', got {decision!r}."
        )
    instructions = str(data.get("instructions", "")).strip()
    if decision == "fix":
        if not instructions:
            raise ValueError("Reviewer 'fix' decision requires non-empty instructions.")
        tok = estimate_tokens(instructions)
        if tok > MAX_FIX_INSTRUCTIONS_TOKENS:
            raise ValueError(
                f"Reviewer fix instructions exceed {MAX_FIX_INSTRUCTIONS_TOKENS} "
                f"tokens ({tok})."
            )
    else:
        instructions = ""
    return ReviewDecision(
        decision=decision,
        instructions=instructions,
        tokens=estimate_tokens(instructions),
    )


def collect_unit_diff(
    workspace_root: Path,
    backup_store: Any,
    task_id: str,
    files: tuple[str, ...] = (),
) -> str:
    """Build a combined unified diff for `task_id` from backups vs disk."""
    if backup_store is None or not task_id:
        return ""
    try:
        entries = backup_store.task_entries(task_id)
    except (OSError, ValueError):
        return ""
    seen: set[str] = set()
    diffs: list[str] = []
    for entry in entries:
        relpath = str(getattr(entry, "target_path", ""))
        if not relpath or relpath in seen:
            continue
        if files and relpath not in files:
            continue
        seen.add(relpath)
        target = workspace_root / relpath
        after_text = ""
        if target.is_file():
            try:
                after_text = target.read_text(encoding="utf-8", errors="replace")
            except OSError:
                after_text = ""
        before_text = ""
        if getattr(entry, "action", "modified") != "created":
            backup_path = getattr(entry, "backup_path", None)
            if backup_path is not None:
                bp = Path(backup_path)
                if not bp.is_absolute():
                    bp = workspace_root / bp
                if bp.is_file():
                    try:
                        before_text = bp.read_text(encoding="utf-8", errors="replace")
                    except OSError:
                        before_text = ""
        diff_lines = list(
            difflib.unified_diff(
                before_text.splitlines(keepends=True),
                after_text.splitlines(keepends=True),
                fromfile=f"a/{relpath}",
                tofile=f"b/{relpath}",
            )
        )
        diff = "".join(diff_lines)
        if diff:
            diffs.append(diff)
    return "\n\n".join(diffs)


def build_review_payload(
    workspace_root: str | Path,
    unit: PlanUnit | None,
    diff_text: str,
    *,
    files: tuple[str, ...] = (),
    extra_secrets: tuple[str, ...] = (),
    max_tokens: int = MAX_REVIEW_DIFF_TOKENS,
) -> OutboundPayload:
    """Build an outbound-guarded review payload containing unit, diff, and outline."""
    root = Path(workspace_root).resolve()
    target_files = unit.files if unit is not None else files
    unit_block = (
        f"Unit {unit.id} ({', '.join(unit.files)}): {unit.description}"
        if unit is not None
        else f"Combined task diff ({', '.join(target_files)})"
    )
    sections = [
        OutboundSection(name="unit", text=unit_block, files=target_files, trim=False),
        OutboundSection(
            name="diff",
            text="Diff:\n" + (diff_text.strip() or "(empty diff)"),
            files=target_files,
            trim=True,
        ),
    ]
    outline = outlines_block(root, target_files) if target_files else ""
    if outline:
        sections.append(
            OutboundSection(
                name="outlines",
                text=outline,
                files=target_files,
                trim=True,
            )
        )
    return build_outbound(
        root,
        "review",
        REVIEW_SYSTEM_PROMPT,
        tuple(sections),
        max_tokens=max_tokens,
        extra_secrets=extra_secrets,
        trim_order=("outlines", "diff"),
    )


def _prompt_user_choice(
    unit_label: str,
    instructions: str,
    input_fn: Callable[[str], str],
    output: TextIO,
) -> str:
    """Prompt the user when 2 fix rounds fail to reach approval."""
    output.write(
        f"[review] {unit_label} still has reviewer concerns after "
        f"{MAX_REVIEW_ROUNDS} fix rounds:\n  {instructions}\n"
        "[review] Keep current changes [k] or revert task [r]? "
    )
    output.flush()
    try:
        answer = input_fn("").strip().lower()
    except EOFError:
        return "k"
    return "r" if answer.startswith("r") else "k"


def run_review_pass(
    workspace_root: str | Path,
    gateway: PlannerGateway,
    unit: PlanUnit | None,
    diff_provider: Callable[[], str],
    fix_runner: Callable[[str, int], bool] | None = None,
    *,
    extra_secrets: tuple[str, ...] = (),
    input_fn: Callable[[str], str] = input,
    output: TextIO | None = None,
    max_rounds: int = MAX_REVIEW_ROUNDS,
    unit_id: str | None = None,
) -> ReviewOutcome:
    """Run up to `max_rounds` review->fix iterations, skipping safely on error."""
    out = output if output is not None else sys.stdout
    calls = 0
    total_tokens = 0
    total_cost = 0.0
    last_instructions = ""
    label = unit.id if unit is not None else "final"

    for round_idx in range(1, max(1, max_rounds) + 1):
        diff_text = diff_provider()
        if not diff_text.strip():
            return ReviewOutcome(
                status="approved",
                rounds=round_idx - 1,
                calls=calls,
                tokens=total_tokens,
                cost_usd=total_cost,
            )
        try:
            payload = build_review_payload(
                workspace_root,
                unit,
                diff_text,
                extra_secrets=extra_secrets,
            )
            response = gateway.complete(payload, stage="review")
        except BudgetExceededError:
            raise
        except (PlannerCallError, ProviderError, ValueError) as exc:
            out.write(f"[review] Skipped ({exc}); permission prompts remain active.\n")
            out.flush()
            return ReviewOutcome(
                status="skipped",
                rounds=round_idx - 1,
                message=str(exc),
                calls=calls,
                tokens=total_tokens,
                cost_usd=total_cost,
            )
        calls += 1
        total_tokens += response.prompt_tokens + response.completion_tokens
        total_cost += float(getattr(response, "cost_usd", 0.0))

        try:
            decision = parse_review_decision(response.text)
        except ValueError as exc:
            out.write(f"[review] Skipped invalid review JSON ({exc}).\n")
            out.flush()
            return ReviewOutcome(
                status="skipped",
                rounds=round_idx,
                message=str(exc),
                calls=calls,
                tokens=total_tokens,
                cost_usd=total_cost,
            )

        if decision.decision == "approve":
            status = "approved" if round_idx == 1 else "fixed"
            return ReviewOutcome(
                status=status,
                rounds=round_idx,
                calls=calls,
                tokens=total_tokens,
                cost_usd=total_cost,
            )

        last_instructions = decision.instructions
        if fix_runner is None or round_idx >= max_rounds:
            break
        fix_runner(last_instructions, round_idx)

    choice = _prompt_user_choice(label, last_instructions, input_fn, out)
    return ReviewOutcome(
        status="escalated",
        rounds=max_rounds,
        instructions=last_instructions,
        message=f"user_choice:{choice}",
        calls=calls,
        tokens=total_tokens,
        cost_usd=total_cost,
    )
