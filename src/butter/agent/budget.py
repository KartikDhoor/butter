"""Token estimation, provider-usage calibration, and /context budget table.

Implements Part 2 Section 14 & Part 3 Section 7.1–7.2 (Session 3.5).
"""

from __future__ import annotations

import json
import math
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from butter.agent.prompts import ESTIMATED_CHARS_PER_TOKEN, build_system_prompt
from butter.core import Message

if TYPE_CHECKING:
    from butter.agent.loop import Agent

DEFAULT_WINDOW_TOKENS = 8192
RULES_BUDGET_CAP_TOKENS = 1500
DEFAULT_DEMOTE_AFTER_TURNS = 4
_MIN_FACTOR = 0.5
_MAX_FACTOR = 2.5


def _format_tool_stub(msg: Message, call_args: dict[str, Any] | None) -> str:
    """Format a one-line demotion stub for an old tool result."""
    tool_name = msg.tool_name or "tool"
    detail_parts: list[str] = []
    if call_args:
        path = call_args.get("path") or call_args.get("command")
        if isinstance(path, str) and path:
            detail_parts.append(path[:60])
        start = call_args.get("start_line")
        end = call_args.get("end_line")
        if start is not None or end is not None:
            detail_parts.append(f"lines {start or 1}-{end or 'end'}")
    detail = " ".join(detail_parts)
    prefix = f"{tool_name} {detail}".strip()
    return f"[{prefix}: {len(msg.content):,} chars, omitted from context; call again if needed]"


def build_prompt_messages(
    messages: Sequence[Message],
    demote_after_turns: int = DEFAULT_DEMOTE_AFTER_TURNS,
) -> list[Message]:
    """Return a prompt-ready view of messages with old tool results demoted to stubs.

    Full tool outputs remain untouched in the caller's message list / session log.
    """
    if demote_after_turns < 0:
        return list(messages)

    assistant_indices = [i for i, m in enumerate(messages) if m.role == "assistant"]
    total_turns = len(assistant_indices)
    if total_turns <= demote_after_turns:
        return list(messages)

    # Map tool_call_id -> arguments from assistant messages for informative stubs
    call_args_by_id: dict[str, dict[str, Any]] = {}
    turn_of_index: dict[int, int] = {}
    current_turn = 0
    for idx, m in enumerate(messages):
        if m.role == "assistant":
            current_turn += 1
            for tc in m.tool_calls:
                if tc.id:
                    call_args_by_id[tc.id] = tc.arguments
        turn_of_index[idx] = current_turn

    demoted: list[Message] = []
    for idx, m in enumerate(messages):
        age_turns = total_turns - turn_of_index[idx]
        if (
            m.role == "tool"
            and age_turns > demote_after_turns
            and len(m.content) > 120
        ):
            stub = _format_tool_stub(
                m, call_args_by_id.get(m.tool_call_id) if m.tool_call_id else None
            )
            demoted.append(
                Message(
                    role=m.role,
                    content=stub,
                    tool_call_id=m.tool_call_id,
                    tool_name=m.tool_name,
                    meta={**m.meta, "demoted": True},
                )
            )
        else:
            demoted.append(m)
    return demoted


class TokenEstimator:
    """Length-based token estimator with rolling per-model calibration."""

    def __init__(self, chars_per_token: float = ESTIMATED_CHARS_PER_TOKEN) -> None:
        self.chars_per_token = chars_per_token
        self._factors: dict[str, float] = {}
        self._last_samples: dict[str, tuple[int, int]] = {}

    def get_factor(self, model: str | None = None) -> float:
        """Return the rolling correction factor for a model (1.0 if uncalibrated)."""
        if not model:
            return 1.0
        return self._factors.get(model, 1.0)

    def last_sample(self, model: str | None = None) -> tuple[int, int] | None:
        """Return (estimated_prompt_tokens, actual_prompt_tokens) from the last call."""
        if not model:
            return None
        return self._last_samples.get(model)

    def raw_estimate(self, text: str) -> int:
        """Return uncalibrated len(text) / 3.5 ceiling estimate."""
        if not text:
            return 0
        return math.ceil(len(text) / self.chars_per_token)

    def estimate_text(self, text: str, model: str | None = None) -> int:
        """Estimate tokens for text, scaled by the model's calibration factor."""
        base = self.raw_estimate(text)
        if base == 0:
            return 0
        return math.ceil(base * self.get_factor(model))

    def estimate_messages(
        self,
        messages: Sequence[Message],
        tools: Iterable[Any] | None = None,
        model: str | None = None,
    ) -> int:
        """Estimate total prompt tokens for messages and serialized tool definitions."""
        parts: list[str] = []
        for msg in messages:
            parts.append(msg.content)
            for tc in msg.tool_calls:
                parts.append(tc.name)
                parts.append(json.dumps(tc.arguments, default=str))
        if tools:
            parts.append(serialize_tools_for_budget(tools))
        return self.estimate_text("\n".join(parts), model=model)

    def calibrate(
        self,
        model: str,
        estimated_prompt_tokens: int,
        actual_prompt_tokens: int,
    ) -> float:
        """Update the rolling per-model correction factor from provider usage."""
        if not model or estimated_prompt_tokens <= 0 or actual_prompt_tokens <= 0:
            return self.get_factor(model)

        self._last_samples[model] = (estimated_prompt_tokens, actual_prompt_tokens)
        raw_base = estimated_prompt_tokens / self.get_factor(model)
        if raw_base <= 0:
            return self.get_factor(model)

        observed_factor = actual_prompt_tokens / raw_base
        # Conservative bias: avoid underestimating when close to 1.0
        if 0.95 <= observed_factor < 1.0:
            observed_factor = 1.0
        old_factor = self.get_factor(model)
        updated = 0.7 * old_factor + 0.3 * observed_factor
        clamped = max(_MIN_FACTOR, min(_MAX_FACTOR, updated))
        self._factors[model] = clamped
        return clamped


def serialize_tools_for_budget(tools: Iterable[Any]) -> str:
    """Serialize visible tool definitions into compact JSON for token estimation."""
    payload: list[Any] = []
    for tool in tools:
        if hasattr(tool, "to_ollama_tool"):
            payload.append(tool.to_ollama_tool(compact=True))
        else:
            payload.append(str(tool))
    return json.dumps(payload, separators=(",", ":"), default=str) if payload else ""


@dataclass(frozen=True)
class ContextBudgetZone:
    """Single row in the /context budget breakdown table."""

    name: str
    used_tokens: int
    budget_tokens: int
    share_pct: float


@dataclass(frozen=True)
class ContextBudgetReport:
    """Full context window usage breakdown for /context."""

    model: str
    window_tokens: int
    calibration_factor: float
    last_sample: tuple[int, int] | None
    zones: tuple[ContextBudgetZone, ...]
    total_used_tokens: int
    remaining_tokens: int


def compute_context_budget(
    agent: Agent,
    window_tokens: int = DEFAULT_WINDOW_TOKENS,
) -> ContextBudgetReport:
    """Compute live token usage across all Part 3 Section 7.1 budget zones."""
    window = max(1, window_tokens)
    model_name = getattr(agent.provider, "model", None) or agent.provider.name
    estimator = agent.token_estimator
    visible_tools = agent._visible_tools()

    system_text = build_system_prompt(
        workspace_root=agent.workspace_root,
        tools=visible_tools,
    )
    rules_text = ""
    if agent.rules_loader is not None:
        rules_text, _ = agent.rules_loader.render(touched_paths=agent._touched_paths)
    tools_text = serialize_tools_for_budget(visible_tools)

    prompt_msgs = build_prompt_messages(
        agent.messages,
        demote_after_turns=agent.config.demote_tool_results_after_turns,
    )
    history_msgs = [m for m in prompt_msgs if m.role != "system"]
    history_parts: list[str] = []
    for msg in history_msgs:
        history_parts.append(msg.content)
        for tc in msg.tool_calls:
            history_parts.append(tc.name)
            history_parts.append(json.dumps(tc.arguments, default=str))
    history_text = "\n".join(history_parts)

    sys_used = estimator.estimate_text(system_text, model=model_name)
    rules_used = estimator.estimate_text(rules_text, model=model_name)
    tools_used = estimator.estimate_text(tools_text, model=model_name)
    output_reserve = round(window * 0.15)
    history_used = estimator.estimate_text(history_text, model=model_name)

    sys_budget = round(window * 0.10)
    rules_budget = min(RULES_BUDGET_CAP_TOKENS, round(window * 0.18))
    tools_budget = round(window * 0.12)
    history_budget = max(0, window - (sys_budget + rules_budget + tools_budget + output_reserve))

    zones = (
        ContextBudgetZone("System prompt", sys_used, sys_budget, (sys_used / window) * 100.0),
        ContextBudgetZone("Rules", rules_used, rules_budget, (rules_used / window) * 100.0),
        ContextBudgetZone(
            "Tool definitions", tools_used, tools_budget, (tools_used / window) * 100.0
        ),
        ContextBudgetZone(
            "Output reserve", output_reserve, output_reserve, (output_reserve / window) * 100.0
        ),
        ContextBudgetZone(
            "Conversation history",
            history_used,
            history_budget,
            (history_used / window) * 100.0,
        ),
    )

    total_used = sys_used + rules_used + tools_used + output_reserve + history_used
    remaining = max(0, window - total_used)

    return ContextBudgetReport(
        model=model_name,
        window_tokens=window,
        calibration_factor=estimator.get_factor(model_name),
        last_sample=estimator.last_sample(model_name),
        zones=zones,
        total_used_tokens=total_used,
        remaining_tokens=remaining,
    )


def format_context_table(report: ContextBudgetReport) -> str:
    """Format ContextBudgetReport as a readable table for /context."""
    zone_w = max(len("Zone"), *(len(z.name) for z in report.zones))
    lines = [
        f"Context Budget ({report.model}, window={report.window_tokens} tok, "
        f"calibration={report.calibration_factor:.2f}x):",
        f"{'Zone'.ljust(zone_w)}  {'Used'.rjust(7)}  {'Budget'.rjust(7)}  {'Share'.rjust(6)}",
        f"{'-' * zone_w}  {'-' * 7}  {'-' * 7}  {'-' * 6}",
    ]
    for zone in report.zones:
        lines.append(
            f"{zone.name.ljust(zone_w)}  "
            f"{str(zone.used_tokens).rjust(7)}  "
            f"{str(zone.budget_tokens).rjust(7)}  "
            f"{f'{zone.share_pct:.1f}%'.rjust(6)}"
        )
    lines.append(f"{'-' * zone_w}  {'-' * 7}  {'-' * 7}  {'-' * 6}")
    used_pct = (report.total_used_tokens / report.window_tokens) * 100.0
    lines.append(
        f"{'Total (incl. reserve)'.ljust(zone_w)}  "
        f"{str(report.total_used_tokens).rjust(7)}  "
        f"{str(report.window_tokens).rjust(7)}  "
        f"{f'{used_pct:.1f}%'.rjust(6)}"
    )
    lines.append(f"Remaining headroom: {report.remaining_tokens} tok")
    if report.last_sample is not None:
        est, act = report.last_sample
        lines.append(f"Last provider usage sample: estimated={est} tok, actual={act} tok")
    return "\n".join(lines)
