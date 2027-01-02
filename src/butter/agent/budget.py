"""Token estimation, provider-usage calibration, and /context budget table.

Implements Part 2 Section 14 & Part 3 Section 7.1–7.2 (Session 3.5).
"""

from __future__ import annotations

import json
import math
import time
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from butter.agent.prompts import ESTIMATED_CHARS_PER_TOKEN, build_system_prompt
from butter.core import UNTRUSTED_BEGIN, Message

if TYPE_CHECKING:
    from butter.agent.loop import Agent

DEFAULT_WINDOW_TOKENS = 8192
ZONE_SYSTEM = "System prompt"
ZONE_RULES = "Rules"
ZONE_SKILLS = "Skills"
ZONE_TOOLS = "Tool definitions"
ZONE_FILES = "Files"
ZONE_MEMORY = "Memory"
ZONE_PINNED = "Pinned checklist"
ZONE_RESERVE = "Output reserve"
ZONE_HISTORY = "Conversation history"
RULES_BUDGET_CAP_TOKENS = 1500
MEMORY_BUDGET_TOKENS = 400
DEFAULT_DEMOTE_AFTER_TURNS = 4
DEFAULT_COMPACTION_TRIGGER_RATIO = 0.70
DEFAULT_COMPACTION_KEEP_TURNS = 4
COMPACTION_SUMMARY_PROMPT = (
    "Summarize the work so far in at most 150 words: "
    "goal, files touched, decisions made, what remains. "
    "Do not repeat or summarize the pinned task checklist; it is kept verbatim."
)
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


def serialize_tools_for_budget(tools: Iterable[Any], compact: bool = True) -> str:
    """Serialize visible tool definitions into compact JSON for token estimation."""
    payload: list[Any] = []
    for tool in tools:
        if hasattr(tool, "to_ollama_tool"):
            payload.append(tool.to_ollama_tool(compact=compact))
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

    lean_tier = window <= 6144
    system_text = build_system_prompt(
        workspace_root=agent.workspace_root,
        tools=visible_tools,
        short_tool_descriptions=agent.config.short_descriptions,
        lean=lean_tier,
    )
    rules_text = ""
    if agent.rules_loader is not None:
        rules_text, _ = agent.rules_loader.render(
            touched_paths=agent._touched_paths,
            lean=lean_tier,
        )
    tools_text = serialize_tools_for_budget(
        visible_tools, compact=agent.config.short_descriptions
    )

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

    memory_text = ""
    last_inj = getattr(agent, "_last_memory_injection", None)
    last_inj_text = getattr(last_inj, "text", None) if last_inj is not None else None
    if isinstance(last_inj_text, str) and last_inj_text:
        memory_text = last_inj_text
    else:
        memory_text = agent.memory.render_for_prompt()
    pinned_text = ""
    checklist = getattr(agent, "checklist", None)
    if checklist is not None:
        pinned_text = checklist.render_pinned()
    pinned_used = estimator.estimate_text(pinned_text, model=model_name)
    memory_used = estimator.estimate_text(memory_text, model=model_name)
    sys_used = estimator.estimate_text(system_text, model=model_name)
    rules_used = estimator.estimate_text(rules_text, model=model_name)
    tools_used = estimator.estimate_text(tools_text, model=model_name)
    output_reserve = round(window * 0.15)
    history_used = estimator.estimate_text(history_text, model=model_name)

    sys_budget = round(window * 0.10)
    rules_budget = min(RULES_BUDGET_CAP_TOKENS, round(window * 0.18))
    tools_budget = round(window * 0.12)
    memory_budget = min(MEMORY_BUDGET_TOKENS, round(window * 0.06))
    pinned_budget = min(150, round(window * 0.02))
    history_budget = max(
        0,
        window
        - (
            sys_budget
            + rules_budget
            + tools_budget
            + memory_budget
            + pinned_budget
            + output_reserve
        ),
    )

    zones = (
        ContextBudgetZone(ZONE_SYSTEM, sys_used, sys_budget, (sys_used / window) * 100.0),
        ContextBudgetZone(ZONE_RULES, rules_used, rules_budget, (rules_used / window) * 100.0),
        ContextBudgetZone(
            ZONE_TOOLS, tools_used, tools_budget, (tools_used / window) * 100.0
        ),
        ContextBudgetZone(
            ZONE_MEMORY,
            memory_used,
            memory_budget,
            (memory_used / window) * 100.0,
        ),
        ContextBudgetZone(
            ZONE_PINNED,
            pinned_used,
            pinned_budget,
            (pinned_used / window) * 100.0,
        ),
        ContextBudgetZone(
            ZONE_RESERVE, output_reserve, output_reserve, (output_reserve / window) * 100.0
        ),
        ContextBudgetZone(
            ZONE_HISTORY,
            history_used,
            history_budget,
            (history_used / window) * 100.0,
        ),
    )

    total_used = (
        sys_used
        + rules_used
        + tools_used
        + memory_used
        + pinned_used
        + output_reserve
        + history_used
    )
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


@dataclass(frozen=True)
class CompactionResult:
    """Outcome of a context compaction pass."""

    compacted: bool
    method: str  # "none", "model", "mechanical"
    turns_compacted: int
    notice: str
    messages_before: int
    messages_after: int
    history_tokens_before: int
    history_tokens_after: int


def _find_keep_recent_start(
    messages: Sequence[Message],
    min_index: int,
    keep_recent_turns: int,
) -> int:
    """Find the message index preserving the last K turns verbatim without splitting tool calls."""
    if keep_recent_turns <= 0:
        return len(messages)
    user_turn_starts = [
        idx for idx in range(min_index, len(messages)) if messages[idx].role == "user"
    ]
    if len(user_turn_starts) <= keep_recent_turns:
        return min_index
    return user_turn_starts[-keep_recent_turns]


def _format_middle_transcript(middle: Sequence[Message]) -> str:
    """Format middle messages into a compact transcript for model summarization.

    Untrusted tool output is never copied into the summary input, so a web page
    cannot write text into a trusted summary.
    """
    lines: list[str] = []
    for msg in middle:
        if msg.role == "tool":
            if UNTRUSTED_BEGIN in msg.content or msg.meta.get("untrusted"):
                snippet = "[untrusted content omitted from summary input]"
            else:
                snippet = msg.content.replace("\n", " ")[:180]
            lines.append(f"[tool:{msg.tool_name or 'tool'}] {snippet}")
        elif msg.meta.get("attachment"):
            lines.append(f"[{msg.role}] [attachment content omitted; see Pinned attachments]")
        else:
            snippet = msg.content.replace("\n", " ")[:300]
            lines.append(f"[{msg.role}] {snippet}")
    return "\n".join(lines)


def _mechanical_summary(middle: Sequence[Message], touched_paths: Sequence[str]) -> str:
    """Build deterministic fallback summary dropping oldest tool outputs and assistant text."""
    files: list[str] = list(dict.fromkeys(touched_paths))
    for msg in middle:
        for tc in msg.tool_calls:
            path = tc.arguments.get("path")
            if isinstance(path, str) and path and path not in files:
                files.append(path)

    user_goals = [
        msg.content.strip().splitlines()[0][:120]
        for msg in middle
        if msg.role == "user" and msg.content.strip()
    ]
    parts = ["Mechanical compaction applied (oldest tool results and assistant text dropped)."]
    if files:
        parts.append(f"Files touched: {', '.join(files[:15])}.")
    if user_goals:
        parts.append(f"Earlier requests: {'; '.join(user_goals[-3:])}.")
    return " ".join(parts)


def _is_valid_summary(text: str) -> bool:
    """Return True if model summary output is usable and non-garbage."""
    cleaned = text.strip()
    return len(cleaned) >= 12 and any(ch.isalpha() for ch in cleaned)


def compact_messages(
    agent: Agent,
    window_tokens: int = DEFAULT_WINDOW_TOKENS,
    keep_recent_turns: int = DEFAULT_COMPACTION_KEEP_TURNS,
    trigger_ratio: float = DEFAULT_COMPACTION_TRIGGER_RATIO,
    force: bool = False,
) -> CompactionResult:
    """Compact conversation history when estimated history exceeds trigger_ratio of budget."""
    before_budget = compute_context_budget(agent, window_tokens=window_tokens)
    hist_zone = next(z for z in before_budget.zones if z.name == "Conversation history")
    msg_count_before = len(agent.messages)

    if not force and (
        hist_zone.budget_tokens <= 0
        or hist_zone.used_tokens <= hist_zone.budget_tokens * trigger_ratio
    ):
        return CompactionResult(
            compacted=False,
            method="none",
            turns_compacted=0,
            notice="",
            messages_before=msg_count_before,
            messages_after=msg_count_before,
            history_tokens_before=hist_zone.used_tokens,
            history_tokens_after=hist_zone.used_tokens,
        )

    first_user_idx = next(
        (i for i, m in enumerate(agent.messages) if m.role == "user"),
        None,
    )
    if first_user_idx is None:
        return CompactionResult(
            compacted=False,
            method="none",
            turns_compacted=0,
            notice="",
            messages_before=msg_count_before,
            messages_after=msg_count_before,
            history_tokens_before=hist_zone.used_tokens,
            history_tokens_after=hist_zone.used_tokens,
        )

    middle_start = first_user_idx + 1
    keep_start = _find_keep_recent_start(agent.messages, middle_start, keep_recent_turns)
    middle = agent.messages[middle_start:keep_start]
    if not middle:
        return CompactionResult(
            compacted=False,
            method="none",
            turns_compacted=0,
            notice="",
            messages_before=msg_count_before,
            messages_after=msg_count_before,
            history_tokens_before=hist_zone.used_tokens,
            history_tokens_after=hist_zone.used_tokens,
        )

    turns_compacted = max(
        1,
        sum(1 for m in middle if m.role in ("user", "assistant")),
    )
    transcript = _format_middle_transcript(middle)
    method = "mechanical"
    summary_body = ""
    summary_messages = [
        Message(role="system", content=COMPACTION_SUMMARY_PROMPT),
        Message(role="user", content=transcript),
    ]
    summary_started = time.perf_counter()
    try:
        resp = agent.provider.chat(messages=summary_messages, tools=None)
        summary_wall_ms = int((time.perf_counter() - summary_started) * 1000)
        record_usage = getattr(agent, "record_usage", None)
        if callable(record_usage):
            record_usage(
                resp,
                prompt_messages=summary_messages,
                tools=None,
                wall_ms=summary_wall_ms,
                actor="system",
            )
        candidate = resp.message.content.strip()
        if _is_valid_summary(candidate):
            summary_body = candidate
            method = "model"
    except Exception:
        summary_body = ""

    if not summary_body:
        summary_body = _mechanical_summary(middle, agent._touched_paths)
        method = "mechanical"

    summary_msg = Message(
        role="system",
        content=f"[Conversation summary]\n{summary_body}",
        meta={"compaction": method, "turns_compacted": turns_compacted},
    )
    agent.messages = [
        *agent.messages[:middle_start],
        summary_msg,
        *agent.messages[keep_start:],
    ]

    after_budget = compute_context_budget(agent, window_tokens=window_tokens)
    hist_after = next(z for z in after_budget.zones if z.name == "Conversation history")
    notice = f"Compacted {turns_compacted} turns into a summary."
    return CompactionResult(
        compacted=True,
        method=method,
        turns_compacted=turns_compacted,
        notice=notice,
        messages_before=msg_count_before,
        messages_after=len(agent.messages),
        history_tokens_before=hist_zone.used_tokens,
        history_tokens_after=hist_after.used_tokens,
    )
