"""Agent loop orchestrating the reason-act cycle between provider and tool executor."""

from __future__ import annotations

import inspect
import json
import re
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from butter.agent.budget import (
    DEFAULT_COMPACTION_KEEP_TURNS,
    DEFAULT_COMPACTION_TRIGGER_RATIO,
    DEFAULT_DEMOTE_AFTER_TURNS,
    DEFAULT_WINDOW_TOKENS,
    TokenEstimator,
    build_prompt_messages,
    compact_messages,
)
from butter.agent.prompts import build_system_prompt
from butter.core import Message, Risk, ToolCall, ToolResult
from butter.health.ladder import LoopBreaker
from butter.health.ledger import FailureLedger
from butter.health.taxonomy import classify_provider_failure, event_for, path_from_args
from butter.memory import (
    SAVE_LIMIT_MESSAGE,
    HitTracker,
    MarkdownMemoryStore,
    MemoryIndex,
    MemoryInjectionResult,
    MemoryStore,
    SaveLimiter,
    inject_memories,
    resolve_remember_text,
)
from butter.providers.base import Provider, ProviderUnavailable, RateLimited
from butter.session.audit import AuditLogger
from butter.tools.executor import ToolExecutor
from butter.tools.plan_state import TaskChecklist
from butter.ui.events import (
    ContextNotice,
    Event,
    EventBus,
    ProviderCallFinished,
    ProviderCallStarted,
    ProviderHeartbeat,
    TaskFinished,
    ThinkingDelta,
    ToolFinished,
    ToolRequested,
)
from butter.usage import (
    UsageEvent,
    UsageFooter,
    UsageLedger,
    provider_is_local,
)


@dataclass
class AgentConfig:
    """Configuration limits for the agent loop."""

    max_turns: int = 12
    max_calls_per_turn: int = 4
    max_failures: int = 3
    max_repeated_calls: int = 3
    max_repeated_halt: int = 4
    demote_tool_results_after_turns: int = DEFAULT_DEMOTE_AFTER_TURNS
    context_window_tokens: int = DEFAULT_WINDOW_TOKENS
    compaction_trigger_ratio: float | None = DEFAULT_COMPACTION_TRIGGER_RATIO
    compaction_keep_turns: int = DEFAULT_COMPACTION_KEEP_TURNS
    short_descriptions: bool = True
    mcp_tools_enabled_for_session: bool = False
    preset_name: str = "qwen2.5-coder:3b"
    system_prompt_override: str | None = None
    retry_max_retries: int = 3
    retry_base_delay: float = 20.0
    retry_max_delay: float = 120.0
    offline: bool = False
    no_web: bool = False
    memory_inject: bool = True
    memory_max_inject: int = 3
    memory_floor: float = 0.0
    memory_soft_cap: int = 200
    skip_post_tool_summary: bool = False
    heartbeat_interval_s: float = 1.5
    allowed_existing_write_files: set[str] | None = None


@dataclass
class AgentResult:
    """Result returned by the agent upon task completion or stoppage."""

    text: str
    finish_reason: str  # "done", "turn_limit", "stuck", "cancelled", "truncated"
    turns: int
    messages: list[Message] = field(default_factory=list)
    tool_calls_count: int = 0
    provider_finish_reason: str | None = None

    def __str__(self) -> str:
        return self.text


_LENGTH_FINISH_REASONS: frozenset[str] = frozenset(
    {"length", "max_tokens", "max_output_tokens"}
)


_EMPTY_FENCE_RE = re.compile(r"^\s*```[a-zA-Z0-9_-]*\s*```\s*$")
_NARRATION_CALL_RE = re.compile(
    r"\b(?:I'll|I will|Let's|Let me)\s+(?:use|call|run)\s+(?:the\s+)?`?([a-z_][a-z0-9_]*)`?\b",
    re.IGNORECASE,
)


def _should_nudge_tool_call(content: str, available_tools: set[str]) -> bool:
    """Return True when a model emitted an empty code fence or narrated an unexecuted tool call."""
    if not content:
        return False
    if _EMPTY_FENCE_RE.match(content):
        return True
    match = _NARRATION_CALL_RE.search(content)
    return bool(match and match.group(1).lower() in available_tools)


_READ_ONLY_STARTERS = (
    "show",
    "what",
    "which",
    "where",
    "why",
    "how",
    "list",
    "explain",
    "read",
    "tell",
    "describe",
    "display",
    "print",
    "open",
    "find",
    "search",
)
_ACTION_VERBS_RE = re.compile(
    r"\b(?:"
    r"creat(?:e|es|ed|ing)|writ(?:e|es|ing)|add(?:s|ed|ing)?|edit(?:s|ed|ing)?|"
    r"updat(?:e|es|ed|ing)|fix(?:es|ed|ing)?|chang(?:e|es|ed|ing)|mak(?:e|es|ing)|"
    r"renam(?:e|es|ed|ing)|delet(?:e|es|ed|ing)|remov(?:e|es|ed|ing)|"
    r"refactor(?:s|ed|ing)?|implement(?:s|ed|ing)?|replac(?:e|es|ed|ing)|"
    r"run(?:s|ning)?|test(?:s|ed|ing)?|install(?:s|ed|ing)?|build(?:s|ing)?|"
    r"generat(?:e|es|ed|ing)|sav(?:e|es|ed|ing)|append(?:s|ed|ing)?|"
    r"insert(?:s|ed|ing)?|modif(?:y|ies|ied|ying)|rewrit(?:e|es|ing)|"
    r"mov(?:e|es|ed|ing)|format(?:s|ted|ting)?|put(?:s|ting)?|"
    r"convert(?:s|ed|ing)?|wrap(?:s|ped|ping)?|switch(?:es|ed|ing)?|"
    r"correct(?:s|ed|ing)?"
    r")\b",
    re.IGNORECASE,
)

_QUESTION_START_RE = re.compile(
    r"^(?:what|how|why|which|where|when|who|does|is|are|explain|show|list|tell|describe)\b",
    re.IGNORECASE,
)
_POLITE_PREFIX_RE = re.compile(
    r"^(?:please|can\s+you|could\s+you|i\s+want\s+you\s+to|now)[\s,]+",
    re.IGNORECASE,
)


def _is_action_request(user_prompt: str) -> bool:
    """Return True when the prompt starts with an action verb (not a question)."""
    s = user_prompt.strip()
    while True:
        nxt = _POLITE_PREFIX_RE.sub("", s, count=1).strip()
        if nxt == s:
            break
        s = nxt
    if not s or _QUESTION_START_RE.match(s):
        return False
    first_word = re.split(r"[\s,?!.:;]+", s, maxsplit=1)[0]
    return bool(_ACTION_VERBS_RE.fullmatch(first_word))


def _is_read_only_question(user_prompt: str) -> bool:
    """Return True when prompt is a question/read request with no write/run action verbs."""
    low = user_prompt.strip().lower()
    if not low:
        return False
    first_word = re.split(r"[\s,?!.:;]+", low, maxsplit=1)[0]
    looks_like_query = (first_word in _READ_ONLY_STARTERS) or ("?" in low)
    if not looks_like_query:
        return False
    return not bool(_ACTION_VERBS_RE.search(low))


def _is_undo_request(user_prompt: str) -> bool:
    """Return True only for bare undo/revert/rollback requests (not target-state edits)."""
    cleaned = re.sub(r"[.!?]+$", "", " ".join(user_prompt.strip().lower().split()))
    if not cleaned:
        return False
    verb = r"(?:undo|revert|roll\s+back|rollback)"
    pattern = (
        rf"^{verb}(?:"
        r"\s+(?:that|it|this|everything|all)"
        r"|\s+the\s+(?:last|previous|latest)\s+(?:changes?|edits?)"
        r"(?:\s+(?:to|in|for)\s+\S+)?"
        r")?$"
    )
    return bool(re.match(pattern, cleaned))


def _is_length_finish_reason(raw_reason: str | None) -> bool:
    """Return True when the provider stop reason means the output token limit was hit."""
    return str(raw_reason or "").strip().lower() in _LENGTH_FINISH_REASONS


class _ToolCallStreamBuffer:
    """Buffers streamed deltas that look like raw tool-call JSON or tag blocks.

    If the turn produces tool calls, buffered tool-call markup is suppressed.
    If the turn finishes as plain text, the buffered text is flushed to on_delta.
    """

    def __init__(self, downstream: Callable[[str], None]) -> None:
        self._downstream = downstream
        self._emitted_any = False
        self._buffering = False
        self._buffer: list[str] = []

    def on_delta(self, delta: str) -> None:
        if not delta:
            return

        if self._buffering:
            self._buffer.append(delta)
            return

        if not self._emitted_any:
            stripped = delta.lstrip()
            if not stripped:
                # Defer leading whitespace until we see the first non-whitespace token
                self._buffer.append(delta)
                return
            if stripped.startswith(("{", "```", "<")):
                self._buffering = True
                self._buffer.append(delta)
                return
            # Plain text start: flush any deferred whitespace + this delta
            if self._buffer:
                self._downstream("".join(self._buffer))
                self._buffer.clear()
            self._emitted_any = True
            self._downstream(delta)
            return

        # Mid-stream: if a tool-call tag or JSON block starts after prose, buffer it
        if "<function_name>" in delta or '\n{"name"' in delta or "\n```" in delta:
            self._buffering = True
            self._buffer.append(delta)
            return

        self._downstream(delta)

    def finalize(self, has_tool_calls: bool) -> None:
        """Flush buffered text if no tool calls were produced; discard otherwise."""
        if not self._buffer:
            return
        if not has_tool_calls:
            self._downstream("".join(self._buffer))
        self._buffer.clear()


class Agent:
    """Core agent driving the reason-act loop.

    Connects a Provider (Ollama or FakeProvider) to a ToolExecutor (with safety pipeline),
    managing message history, prompt assembly, and execution limits.
    """

    def __init__(
        self,
        provider: Provider,
        executor: ToolExecutor,
        config: AgentConfig | None = None,
        workspace_root: str | Path | None = None,
        rules_loader: Any = None,
        token_estimator: TokenEstimator | None = None,
        on_message: Callable[[Message], None] | None = None,
        event_bus: EventBus | None = None,
        mcp_manager: Any = None,
        loop_breaker: LoopBreaker | None = None,
        failure_ledger: FailureLedger | None = None,
        audit_logger: AuditLogger | None = None,
        on_provider_unavailable: Callable[[BaseException], bool] | None = None,
        usage_ledger: UsageLedger | None = None,
    ) -> None:
        self.provider = provider
        self.executor = executor
        self.on_message = on_message
        self.event_bus = event_bus if event_bus is not None else EventBus()
        self.mcp_manager = mcp_manager
        self.loop_breaker = loop_breaker or LoopBreaker()
        self.failure_ledger = failure_ledger or getattr(executor, "ledger", None)
        self.audit_logger = audit_logger or getattr(executor, "audit_logger", None)
        self.on_provider_unavailable = on_provider_unavailable
        self.usage_ledger = usage_ledger
        self.config = config or AgentConfig()
        self.rules_loader = rules_loader
        self.token_estimator = token_estimator or TokenEstimator()
        self._touched_paths: list[str] = []
        self._read_cache: dict[tuple[str, int | None, int | None], tuple[int, int]] = {}
        self._sys_prompt_cache: tuple[tuple[Any, ...], str] | None = None

        if workspace_root:
            self.workspace_root = Path(workspace_root).resolve()
        else:
            self.workspace_root = self.executor.guard.root

        self.memory = MemoryStore(self.workspace_root)
        self.memory_store = MarkdownMemoryStore(self.workspace_root)
        self.memory_index = MemoryIndex(self.memory_store)
        self.save_limiter = SaveLimiter()
        self.hit_tracker = HitTracker(self.memory_store)
        self._memory_count: int | None = None
        mem_tool = self.executor.registry.get("memory")
        set_on_change = getattr(mem_tool, "set_on_change", None)
        if callable(set_on_change):
            set_on_change(self.invalidate_memory_count)
        self._last_memory_injection = MemoryInjectionResult("", 0, 0, 0, ())
        self.messages: list[Message] = []
        self.backup_store = getattr(
            self.executor.registry.get("write_file"), "backup_store", None
        )
        self.checklist = TaskChecklist(
            self.workspace_root, backup_store=self.backup_store
        )
        self._task_id: str | None = None
        self._session_id: str = ""
        self._task_seq = 0

    def memory_fact_count(self) -> int:
        """Return the cached memory fact count used by footer rendering."""
        if self._memory_count is None:
            self._memory_count = len(self.memory_store.list())
        return self._memory_count

    def invalidate_memory_count(self) -> None:
        """Drop the cached fact count after a memory add or forget."""
        self._memory_count = None

    def _emit(self, event: Event) -> None:
        """Emit an event on the agent's EventBus."""
        self.event_bus.emit(event)

    def new_task_id(self) -> str:
        """Return a fresh task id like `t-20270324-101502-1`."""
        self._task_seq += 1
        stamp = time.strftime("%Y%m%d-%H%M%S")
        return f"t-{stamp}-{self._task_seq}"

    def _emit_notice(
        self, message: str, on_notice: Callable[[str], None] | None = None
    ) -> None:
        """Emit a ContextNotice and forward to legacy on_notice callback."""
        self._emit(ContextNotice(message=message))
        if on_notice is not None:
            on_notice(message)

    def _finish(
        self,
        *,
        text: str,
        finish_reason: str,
        turns: int,
        tool_calls_count: int,
        provider_finish_reason: str | None = None,
    ) -> AgentResult:
        """Emit TaskFinished and build the final AgentResult."""
        self._emit(
            TaskFinished(
                reason=finish_reason,
                turns=turns,
                tool_calls_count=tool_calls_count,
                text=text,
            )
        )
        return AgentResult(
            text=text,
            finish_reason=finish_reason,
            turns=turns,
            messages=list(self.messages),
            tool_calls_count=tool_calls_count,
            provider_finish_reason=provider_finish_reason,
        )

    def _record(self, message: Message) -> None:
        """Append one message and notify the persistence callback."""
        self.messages.append(message)
        if self.on_message is not None:
            self.on_message(message)

    def _visible_tools(self, user_prompt: str = "") -> list[Any]:
        """Return tools permitted for exposure to the model in the active mode."""
        policy_mode = getattr(self.executor.policy, "mode", "ask")
        mode = policy_mode if isinstance(policy_mode, str) else "ask"
        online_off = self.config.offline or self.config.no_web
        tools = list(self.executor.registry.for_model(mode=mode, offline=online_off))
        filter_fn = getattr(self.executor.policy, "filter_tools", None)
        if callable(filter_fn):
            tools = list(filter_fn(tools))
        if user_prompt and not re.search(
            r"\b(remember|forget|memory|note)\b", user_prompt, re.IGNORECASE
        ):
            tools = [t for t in tools if getattr(t, "name", "") != "memory"]
        if (
            user_prompt
            and self.config.allowed_existing_write_files is None
            and _is_read_only_question(user_prompt)
        ):
            tools = [
                t
                for t in tools
                if getattr(t, "name", "") not in ("write_file", "edit_file", "run_command")
            ]
        # Block 13H: hide MCP tools on <= 8k windows unless enabled or keyword-matched (top-3)
        mcp_tools = [t for t in tools if getattr(t, "name", "").startswith("mcp__")]
        if (
            mcp_tools
            and self.config.context_window_tokens <= 8192
            and not self.config.mcp_tools_enabled_for_session
        ):
            from butter.mcp.presets import select_top_mcp_tools

            kept_mcp = {
                getattr(t, "name", "")
                for t in select_top_mcp_tools(mcp_tools, user_prompt, top_k=3)
            }
            tools = [
                t
                for t in tools
                if not getattr(t, "name", "").startswith("mcp__")
                or getattr(t, "name", "") in kept_mcp
            ]
        return tools

    def build_system_prompt(self, user_query: str = "") -> str:
        """Construct system prompt with Butter identity, workspace root, and tools."""
        if self.config.system_prompt_override:
            return self.config.system_prompt_override

        policy_mode = getattr(self.executor.policy, "mode", "ask")
        mem_mtime: int | None = None
        try:
            mem_mtime = self.memory.path.stat().st_mtime_ns
        except OSError:
            mem_mtime = None
        mem_dir_mtime: int | None = None
        try:
            mem_dir_mtime = self.memory_store.memory_dir.stat().st_mtime_ns
        except OSError:
            mem_dir_mtime = None
        mcp_sel = self.executor.registry.mcp_selection()
        mcp_sel_key = (
            None if mcp_sel is None else tuple(sorted(mcp_sel))
        )
        cache_key = (
            policy_mode,
            self.config.offline,
            self.config.no_web,
            self.config.short_descriptions,
            self.config.memory_inject,
            user_query,
            tuple(self._touched_paths),
            mem_mtime,
            mem_dir_mtime,
            len(self.executor.registry),
            len(getattr(self.rules_loader, "_session_rules", ())),
            mcp_sel_key,
            self.checklist.revision,
            bool(
                user_query
                and re.search(r"\b(remember|forget|memory|note)\b", user_query, re.IGNORECASE)
            ),
            bool(
                user_query
                and self.config.allowed_existing_write_files is None
                and _is_read_only_question(user_query)
            ),
        )
        if self._sys_prompt_cache is not None and self._sys_prompt_cache[0] == cache_key:
            return self._sys_prompt_cache[1]

        lean_tier = self.config.context_window_tokens <= 6144
        base = build_system_prompt(
            workspace_root=self.workspace_root,
            tools=self._visible_tools(user_query),
            short_tool_descriptions=self.config.short_descriptions,
            lean=lean_tier,
        )
        parts = [base]
        if self.rules_loader is not None:
            rules_text, _ = self.rules_loader.render(
                touched_paths=self._touched_paths,
                lean=lean_tier,
            )
            if rules_text:
                parts.append(rules_text)
        memory_text = ""
        if self.config.memory_inject:
            memory_text = self.memory.render_for_prompt()
            if not memory_text and user_query.strip():
                inj = inject_memories(
                    self.memory_index,
                    user_query,
                    window_tokens=self.config.context_window_tokens,
                    max_inject=self.config.memory_max_inject,
                    floor=self.config.memory_floor,
                    compact=self.config.short_descriptions,
                    extra_terms=self._touched_paths,
                )
                self._last_memory_injection = inj
                for fact_id in inj.fact_ids:
                    self.hit_tracker.mark(fact_id)
                memory_text = inj.text
            elif not memory_text:
                self._last_memory_injection = MemoryInjectionResult("", 0, 0, 0, ())
        else:
            self._last_memory_injection = MemoryInjectionResult("", 0, 0, 0, ())
        if memory_text:
            parts.append(memory_text)
        pinned_text = self.checklist.render_pinned()
        if pinned_text:
            parts.append(pinned_text)
        rendered = "\n\n".join(parts)
        self._sys_prompt_cache = (cache_key, rendered)
        return rendered

    def _resolve_read_key(
        self, call: ToolCall
    ) -> tuple[Path, tuple[str, int | None, int | None]] | None:
        """Resolve a read_file call to (Path, cache_key), skipping sensitive or invalid paths."""
        if call.name != "read_file":
            return None
        raw_path = call.arguments.get("path")
        if not isinstance(raw_path, str) or not raw_path.strip():
            return None
        from butter.permissions.engine import is_sensitive_path
        from butter.permissions.guard import PathEscape

        try:
            resolved = self.executor.guard.resolve_inside(raw_path)
        except PathEscape:
            return None
        if not resolved.is_file() or is_sensitive_path(raw_path):
            return None
        start_val = call.arguments.get("start_line")
        end_val = call.arguments.get("end_line")
        start_line = int(start_val) if isinstance(start_val, int) else None
        end_line = int(end_val) if isinstance(end_val, int) else None
        return resolved, (resolved.as_posix(), start_line, end_line)

    def _maybe_duplicate_read(self, call: ToolCall) -> ToolResult | None:
        """Return an 'unchanged' stub if the exact range was recently read with same mtime."""
        info = self._resolve_read_key(call)
        if info is None:
            return None
        resolved, key = info
        cached = self._read_cache.get(key)
        if cached is None:
            return None
        cached_mtime, cached_turn = cached
        current_turn = sum(1 for m in self.messages if m.role == "assistant")
        if (current_turn - cached_turn) > self.config.demote_tool_results_after_turns:
            return None
        try:
            mtime_ns = resolved.stat().st_mtime_ns
        except OSError:
            return None
        if mtime_ns != cached_mtime:
            return None
        _, start_line, end_line = key
        span = f"lines {start_line or 1}-{end_line or 'end'}"
        return ToolResult(
            ok=True,
            output=(
                f"[read_file] '{call.arguments.get('path')}' ({span}) is unchanged "
                "since your last read earlier in this session."
            ),
        )

    def _chat_with_retry(
        self,
        messages: list[Message],
        tools: list[Any],
        on_delta: Callable[[str], None] | None,
        cancel_event: threading.Event | None,
        on_notice: Callable[[str], None] | None,
        on_stage: Callable[[str], None] | None = None,
    ) -> Any | None:
        """Call provider.chat, retrying 429/transient 503 with bounded backoff.

        Returns None when cancellation happens during a wait.
        """
        attempt = 0
        supports_stage = "on_stage" in inspect.signature(self.provider.chat).parameters
        while True:
            try:
                if supports_stage:
                    chat_fn: Any = self.provider.chat
                    return chat_fn(
                        messages=messages,
                        tools=tools,
                        on_delta=on_delta,
                        cancel=cancel_event,
                        on_stage=on_stage,
                    )
                return self.provider.chat(
                    messages=messages,
                    tools=tools,
                    on_delta=on_delta,
                    cancel=cancel_event,
                )
            except (RateLimited, ProviderUnavailable) as exc:
                err_low = str(exc).lower()
                is_timeout_err = "timeout" in err_low or "stalled" in err_low
                if isinstance(exc, ProviderUnavailable):
                    self._record_provider_failure(exc)
                    recovered = False
                    if self.on_provider_unavailable is not None and not is_timeout_err:
                        try:
                            recovered = bool(self.on_provider_unavailable(exc))
                        except Exception:
                            recovered = False
                    if recovered:
                        self._emit_notice(
                            "Local model server restarted; retrying the same call.",
                            on_notice,
                        )
                        continue
                retryable = getattr(exc, "retryable", True)
                max_tries = 1 if is_timeout_err else self.config.retry_max_retries
                if not retryable or attempt >= max_tries:
                    raise
                attempt += 1
                retry_after = getattr(exc, "retry_after", None)
                if is_timeout_err:
                    delay = 0.5
                elif isinstance(retry_after, (int, float)) and retry_after >= 0:
                    delay = float(retry_after)
                else:
                    delay = min(
                        self.config.retry_base_delay * (2 ** (attempt - 1)),
                        self.config.retry_max_delay,
                    )
                label = (
                    "Rate limited by provider"
                    if isinstance(exc, RateLimited)
                    else "Provider temporarily unavailable"
                )
                notice_msg = (
                    f"{label}. Waiting {delay:g} s "
                    f"(attempt {attempt}/{self.config.retry_max_retries})."
                )
                self._emit_notice(notice_msg, on_notice)
                if cancel_event is not None:
                    if cancel_event.wait(delay):
                        return None
                else:
                    time.sleep(delay)

    def record_usage(
        self,
        response: Any,
        *,
        prompt_messages: list[Message],
        tools: list[Any] | None,
        wall_ms: int,
        actor: str = "worker",
    ) -> UsageEvent | None:
        """Record one model call in the usage ledger (Session 7.18).

        Provider usage counts win; without them the calibrated estimator marks
        the event `estimated=True`.
        """
        ledger = self.usage_ledger
        if ledger is None:
            return None
        model_name = str(
            getattr(self.provider, "model", None)
            or getattr(self.provider, "model_name", None)
            or self.provider.name
        )
        usage = getattr(response, "usage", None)
        estimated = usage is None or (
            int(getattr(usage, "prompt_tokens", 0) or 0) <= 0
            and int(getattr(usage, "completion_tokens", 0) or 0) <= 0
        )
        if estimated:
            input_tokens = self.token_estimator.estimate_messages(
                prompt_messages, tools=tools, model=model_name
            )
            output_tokens = self.token_estimator.estimate_text(
                str(getattr(getattr(response, "message", None), "content", "") or ""),
                model=model_name,
            )
            cached_tokens = 0
        else:
            input_tokens = max(0, int(getattr(usage, "prompt_tokens", 0) or 0))
            output_tokens = max(
                0, int(getattr(usage, "completion_tokens", 0) or 0)
            )
            cached_tokens = max(
                0, int(getattr(usage, "cached_tokens", 0) or 0)
            )
        event = UsageEvent(
            ts=datetime.now(timezone.utc).isoformat(),
            session=str(getattr(self, "_session_id", "") or ""),
            task_id=str(self._task_id or ""),
            unit_id=None,
            actor=actor,
            provider=str(getattr(self.provider, "name", "unknown")),
            model=model_name,
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            cached_tokens=cached_tokens,
            wall_ms=max(0, int(wall_ms)),
            local=provider_is_local(self.provider),
            cost_usd=0.0,
            estimated=bool(estimated),
        )
        return ledger.record(event)

    def usage_footer(self) -> UsageFooter | None:
        """Return the short usage footer for the active session, if any."""
        if self.usage_ledger is None:
            return None
        return self.usage_ledger.session_footer(
            str(getattr(self, "_session_id", "") or "")
        )

    def _usage_cap_message(self) -> str:
        """Return the refusal text when a cloud budget is at 100%."""
        ledger = self.usage_ledger
        if ledger is None or provider_is_local(self.provider):
            return ""
        status = ledger.budget()
        if not status.capped:
            return ""
        detail = "; ".join(status.reasons) or "budget reached"
        return (
            "Cloud usage cap reached ("
            f"{detail}). Cloud model calls are blocked; local calls still work. "
            "Raise usage.weekly_token_budget or usage.daily_usd_cap in config.toml "
            "to continue."
        )

    def _record_provider_failure(self, exc: BaseException) -> None:
        """Record one provider failure in the ledger and audit JSONL."""
        error_class = classify_provider_failure(exc)
        model = str(getattr(self.provider, "model", None) or self.provider.name)
        provider = str(getattr(self.provider, "name", "unknown"))
        event = event_for(
            tool="provider",
            error_class=error_class,
            model=model,
            provider=provider,
            session=str(getattr(self, "_session_id", "") or ""),
            task_id=str(self._task_id or ""),
            turn=0,
        )
        if self.failure_ledger is not None:
            self.failure_ledger.record(event)
        if self.audit_logger is not None:
            self.audit_logger.log_failure(event.to_record())

    def _set_health_context(self, turn: int) -> None:
        """Feed the current task/turn/model context into the failure ledger."""
        set_ctx = getattr(self.executor, "set_failure_context", None)
        if callable(set_ctx):
            set_ctx(
                session=str(getattr(self, "_session_id", "") or ""),
                task_id=str(self._task_id or ""),
                turn=turn,
                model=str(getattr(self.provider, "model", None) or self.provider.name),
                provider=str(getattr(self.provider, "name", "unknown")),
            )

    def _record_read_cache(self, call: ToolCall, result: ToolResult) -> None:
        """Cache mtime and assistant turn index for a successful read_file call."""
        if not result.ok:
            return
        info = self._resolve_read_key(call)
        if info is None:
            return
        resolved, key = info
        try:
            mtime_ns = resolved.stat().st_mtime_ns
        except OSError:
            return
        current_turn = sum(1 for m in self.messages if m.role == "assistant")
        self._read_cache[key] = (mtime_ns, current_turn)

    def _invalidate_read_cache(self, call: ToolCall) -> None:
        """Drop duplicate-read entries for a file that changed on disk (Session 7.9)."""
        raw_path = call.arguments.get("path")
        if not isinstance(raw_path, str) or not raw_path.strip():
            return
        try:
            resolved = self.executor.guard.resolve_inside(raw_path).as_posix()
        except Exception:
            return
        for key in [key for key in self._read_cache if key[0] == resolved]:
            self._read_cache.pop(key, None)

    def _record_plan_items(self, call: ToolCall, result: ToolResult) -> None:
        """Check the pinned checklist after a successful write or edit (Session 7.10)."""
        if not result.ok or call.name not in {"write_file", "edit_file"}:
            return
        relpaths = list(result.changed_files)
        if not relpaths:
            raw_path = call.arguments.get("path")
            if isinstance(raw_path, str) and raw_path.strip():
                relpaths = [raw_path]
        actions: dict[str, str] = {}
        if self.backup_store is not None and self._task_id is not None:
            for entry in self.backup_store.task_entries(self._task_id):
                actions[entry.target_path] = (
                    "created" if entry.action == "created" else "edited"
                )
        wrote_any = False
        for relpath in relpaths:
            normalized = relpath.replace("\\", "/")
            status = actions.get(normalized, "edited")
            if self.checklist.record(normalized, status=status):
                wrote_any = True
        if wrote_any and self.messages and self.messages[0].role == "system":
            self.messages[0] = Message(
                role="system", content=self.build_system_prompt()
            )

    def run(
        self,
        user_prompt: str,
        reset: bool = True,
        cancel_event: threading.Event | None = None,
        on_tool_activity: Callable[[ToolCall, ToolResult], None] | None = None,
        on_delta: Callable[[str], None] | None = None,
        on_notice: Callable[[str], None] | None = None,
        task_id: str | None = None,
        unit_id: str | None = None,
        manage_plan_lifecycle: bool = True,
    ) -> AgentResult:
        """Execute one user task and flush memory hygiene state in a finally block."""
        self.save_limiter.begin_task()
        self.hit_tracker.begin_task()
        self._task_id = task_id or self.new_task_id()
        self._unit_id = unit_id
        if self.audit_logger is not None and hasattr(self.audit_logger, "set_context"):
            self.audit_logger.set_context(
                actor="worker-model" if unit_id else "worker",
                task_id=self._task_id,
                unit_id=unit_id or "",
                stage="execute" if unit_id else "",
            )
        if self.backup_store is not None:
            self.backup_store.begin_task(self._task_id)
        if manage_plan_lifecycle:
            self.checklist.begin_task(self._task_id)
        mem_tool = self.executor.registry.get("memory")
        set_tracker = getattr(mem_tool, "set_hit_tracker", None)
        if callable(set_tracker):
            set_tracker(self.hit_tracker)
        try:
            return self._run_task(
                user_prompt,
                reset=reset,
                cancel_event=cancel_event,
                on_tool_activity=on_tool_activity,
                on_delta=on_delta,
                on_notice=on_notice,
            )
        finally:
            self.hit_tracker.flush()
            if self.backup_store is not None:
                self.backup_store.end_task()
            self._task_id = None
            self._unit_id = None
            if self.audit_logger is not None and hasattr(
                self.audit_logger, "set_context"
            ):
                self.audit_logger.set_context(
                    actor="", task_id="", unit_id="", stage=""
                )
            if manage_plan_lifecycle and self.checklist.end_task():
                self._emit_notice("[plan] current_plan.md cleared (task finished).")

    def _run_task(
        self,
        user_prompt: str,
        reset: bool = True,
        cancel_event: threading.Event | None = None,
        on_tool_activity: Callable[[ToolCall, ToolResult], None] | None = None,
        on_delta: Callable[[str], None] | None = None,
        on_notice: Callable[[str], None] | None = None,
    ) -> AgentResult:
        """Execute the reason-act loop for a user task.

        Args:
            user_prompt: The user instruction or inquiry.
            reset: Whether to start a new conversation with fresh system prompt.
            cancel_event: Optional cancellation event to abort mid-loop.

        Returns:
            AgentResult containing final text, finish reason, and history.
        """
        reset_fn = getattr(self.executor, "reset_task_state", None)
        if callable(reset_fn):
            reset_fn()
        self.loop_breaker.reset()
        if reset or not self.messages:
            self._read_cache.clear()
            self.messages = [
                Message(
                    role="system",
                    content=self.build_system_prompt(user_query=user_prompt),
                )
            ]
        elif self.messages[0].role == "system":
            self.messages[0] = Message(
                role="system",
                content=self.build_system_prompt(user_query=user_prompt),
            )
        from butter.agent.profiles import (
            build_broad_workspace_snapshot,
            is_broad_workspace_question,
            resolve_model_profile,
        )

        prov_name = str(getattr(self.provider, "name", "ollama"))
        mod_name = str(getattr(self.provider, "model", ""))
        raw_ctx = getattr(self.provider, "num_ctx", None)
        prof = resolve_model_profile(
            prov_name,
            mod_name,
            num_ctx=raw_ctx if isinstance(raw_ctx, int) else None,
        )
        read_files_in_turn: set[str] = set()
        recorded_user_prompt = user_prompt
        if is_broad_workspace_question(user_prompt):
            snap_text, snap_files = build_broad_workspace_snapshot(self.workspace_root, prof)
            read_files_in_turn.update(snap_files)
            if snap_text:
                recorded_user_prompt = (
                    f"{user_prompt}\n\n{snap_text}\n\n"
                    "Use ONLY the real files and outlines above (or call read_file "
                    "if you need full contents). Never invent code or function names."
                )

        self._record(Message(role="user", content=recorded_user_prompt))

        if _is_undo_request(user_prompt):
            return self._finish(
                text=(
                    "I can't undo changes by chat. Use /undo in the CLI or "
                    "Reject in the review bar in VS Code."
                ),
                finish_reason="done",
                turns=0,
                tool_calls_count=0,
            )

        tools: list[Any] = self._visible_tools(user_prompt)
        consecutive_failures = 0
        consecutive_denials_by_tool: dict[str, int] = {}
        consecutive_identical = 0
        last_call_signature: tuple[str, str] | None = None
        total_tool_calls = 0
        narration_nudges = 0
        refusal_nudges = 0
        stray_json_nudges = 0
        fake_tool_nudges = 0
        action_without_tools_nudges = 0
        unfinished_nudges = 0
        readonly_nudges = 0
        action_tool_ran = False
        ran_cmd_in_run = False
        edited_after_failed_cmd = False
        read_tools_ran = 0
        written_files_in_run: list[str] = []
        last_cmd_exit_code: int | None = None
        write_generation = 0
        step_cmd_cache: dict[tuple[str, str], tuple[ToolResult, int]] = {}
        step_call_cache: dict[tuple[str, str], tuple[ToolResult, int]] = {}
        used_web_in_run = False
        run_allowed_files: set[str] = set()
        grounding_nudges = 0
        truth_log: list[str] = []

        if hasattr(self.executor, "max_output_chars_override"):
            if prof.effective_window_tokens <= 6144:
                self.executor.max_output_chars_override = 1500
            elif prof.effective_window_tokens <= 8192:
                self.executor.max_output_chars_override = 3000
            else:
                self.executor.max_output_chars_override = None

        for turn in range(1, self.config.max_turns + 1):
            self._set_health_context(turn)
            recall_count_this_turn = 0
            if cancel_event and cancel_event.is_set():
                return self._finish(
                    text="Cancelled.",
                    finish_reason="cancelled",
                    turns=turn,
                    tool_calls_count=total_tool_calls,
                )

            # 1. Compact if history > 70% of budget, then call provider
            compaction = compact_messages(
                self,
                window_tokens=self.config.context_window_tokens,
                keep_recent_turns=self.config.compaction_keep_turns,
                trigger_ratio=(
                    self.config.compaction_trigger_ratio
                    if self.config.compaction_trigger_ratio is not None
                    else prof.compact_at_ratio
                ),
            )
            if compaction.compacted:
                self._emit_notice(compaction.notice, on_notice)

            model_name = getattr(self.provider, "model", None) or self.provider.name
            prompt_messages = build_prompt_messages(
                self.messages,
                demote_after_turns=self.config.demote_tool_results_after_turns,
            )
            estimated_prompt = self.token_estimator.estimate_messages(
                prompt_messages, tools=tools, model=model_name
            )

            def _emit_delta(delta: str) -> None:
                self._emit(ThinkingDelta(text=delta))
                if on_delta is not None:
                    on_delta(delta)

            cap_message = self._usage_cap_message()
            if cap_message:
                self._emit_notice(cap_message, on_notice)
                return self._finish(
                    text=cap_message,
                    finish_reason="usage_cap",
                    turns=turn,
                    tool_calls_count=total_tool_calls,
                )

            stream_filter = _ToolCallStreamBuffer(_emit_delta)
            trace_ctx = getattr(self.audit_logger, "_trace_ctx", None) or {}
            trace_run_id = trace_ctx.get("run_id") or getattr(
                self.audit_logger, "session_id", ""
            )
            trace_step = trace_ctx.get("step", 0)
            trace_role = trace_ctx.get("role", "agent")
            num_ctx_sent = getattr(self.provider, "num_ctx", None)
            if self.audit_logger is not None:
                self.audit_logger.log_event(
                    "provider_call_start",
                    {
                        "run_id": trace_run_id,
                        "step": trace_step,
                        "role": trace_role,
                        "turn": turn,
                        "model": model_name,
                        "num_ctx": num_ctx_sent,
                        "num_messages": len(prompt_messages),
                        "num_tools": len(tools),
                        "est_prompt_tokens": estimated_prompt,
                    },
                )
            self._emit(ProviderCallStarted())
            call_started = time.perf_counter()
            hb_stage = ["reading prompt"]
            hb_stop = threading.Event()

            def _on_stage(st: str) -> None:
                hb_stage[0] = st

            def _on_stream_delta(delta: str) -> None:
                hb_stage[0] = "generating"
                stream_filter.on_delta(delta)

            def _hb_loop() -> None:
                interval = max(0.2, float(self.config.heartbeat_interval_s))
                last_beat = time.perf_counter()
                while not hb_stop.is_set():
                    time.sleep(0.1)
                    if hb_stop.is_set() or (cancel_event is not None and cancel_event.is_set()):
                        break
                    now_hb = time.perf_counter()
                    if now_hb - last_beat < interval:
                        continue
                    last_beat = now_hb
                    elapsed = int(now_hb - call_started)
                    self._emit(
                        ProviderHeartbeat(
                            stage=hb_stage[0],
                            elapsed_s=elapsed,
                            model=str(model_name),
                        )
                    )

            hb_thread = threading.Thread(target=_hb_loop, daemon=True)
            hb_thread.start()
            try:
                chat_response = self._chat_with_retry(
                    messages=prompt_messages,
                    tools=tools,
                    on_delta=_on_stream_delta,
                    cancel_event=cancel_event,
                    on_notice=on_notice,
                    on_stage=_on_stage,
                )
            finally:
                hb_stop.set()
                hb_thread.join(timeout=1.0)
                call_wall_ms = int((time.perf_counter() - call_started) * 1000)
                self._emit(ProviderCallFinished())
            if chat_response is None:
                return self._finish(
                    text="Cancelled.",
                    finish_reason="cancelled",
                    turns=turn,
                    tool_calls_count=total_tool_calls,
                )
            if self.audit_logger is not None:
                m_info = getattr(chat_response, "metrics", None) or {}
                self.audit_logger.log_event(
                    "provider_call",
                    {
                        "run_id": trace_run_id,
                        "step": trace_step,
                        "role": trace_role,
                        "turn": turn,
                        "model": model_name,
                        "num_ctx": m_info.get("num_ctx", num_ctx_sent),
                        "num_messages": m_info.get("num_messages", len(prompt_messages)),
                        "num_tools": m_info.get("num_tools", len(tools)),
                        "est_prompt_tokens": estimated_prompt,
                        "ttfb_ms": m_info.get("ttfb_ms"),
                        "ttft_ms": m_info.get("ttft_ms"),
                        "total_ms": m_info.get("total_ms", call_wall_ms),
                        "load_duration": m_info.get("load_duration"),
                        "prompt_eval_count": m_info.get("prompt_eval_count"),
                        "prompt_eval_duration": m_info.get("prompt_eval_duration"),
                        "eval_count": m_info.get("eval_count"),
                        "eval_duration": m_info.get("eval_duration"),
                        "total_duration": m_info.get("total_duration"),
                        "done_reason": m_info.get("done_reason", chat_response.finish_reason),
                    },
                )
                if call_wall_ms > 10_000 and getattr(self.provider, "name", "") == "ollama":
                    try:
                        import subprocess as _sp

                        ps_out = _sp.run(
                            ["ollama", "ps"],
                            capture_output=True,
                            text=True,
                            timeout=3,
                            check=False,
                        ).stdout.strip()
                    except Exception as _ps_exc:
                        ps_out = f"error: {_ps_exc}"
                    self.audit_logger.log_event(
                        "ollama_ps",
                        {
                            "run_id": trace_run_id,
                            "step": trace_step,
                            "reason": f"slow_call_{call_wall_ms}ms",
                            "output": ps_out,
                        },
                    )
            self.record_usage(
                chat_response,
                prompt_messages=prompt_messages,
                tools=tools,
                wall_ms=call_wall_ms,
            )
            if chat_response.usage is not None and chat_response.usage.prompt_tokens > 0:
                self.token_estimator.calibrate(
                    model=model_name,
                    estimated_prompt_tokens=estimated_prompt,
                    actual_prompt_tokens=chat_response.usage.prompt_tokens,
                )
            assistant_msg = chat_response.message
            stream_filter.finalize(has_tool_calls=bool(assistant_msg.tool_calls))
            self._record(assistant_msg)

            if chat_response.finish_reason == "cancelled" or (
                cancel_event and cancel_event.is_set()
            ):
                return self._finish(
                    text="Cancelled.",
                    finish_reason="cancelled",
                    turns=turn,
                    tool_calls_count=total_tool_calls,
                )

            # 2. Check if model completed without tool calls
            if not assistant_msg.tool_calls:
                raw_finish = chat_response.finish_reason
                if (
                    narration_nudges == 0
                    and turn < self.config.max_turns
                    and not _is_length_finish_reason(raw_finish)
                    and _should_nudge_tool_call(
                        assistant_msg.content,
                        {t.name.lower() for t in tools},
                    )
                ):
                    narration_nudges += 1
                    self._record(
                        Message(
                            role="user",
                            content=(
                                "You did not emit a tool call. Call the tool now "
                                "instead of describing it or printing an empty code block."
                            ),
                        )
                    )
                    continue
                if (
                    refusal_nudges == 0
                    and turn < self.config.max_turns
                    and not _is_length_finish_reason(raw_finish)
                    and any(
                        phrase in assistant_msg.content.lower()
                        for phrase in (
                            "i'm not able to assist",
                            "i cannot help with that",
                            "i can't help with that",
                            "i am unable to",
                            "i apologize, but i'm not able",
                            "i need more information",
                            "please provide",
                        )
                    )
                ):
                    refusal_nudges += 1
                    nudge_text = (
                        (
                            "Use the tool results above to answer the user's question "
                            "and name the source."
                        )
                        if total_tool_calls > 0
                        else "Continue the current step using the tools."
                    )
                    self._record(
                        Message(
                            role="user",
                            content=nudge_text,
                        )
                    )
                    continue
                if _is_length_finish_reason(raw_finish):
                    notice = (
                        "Answer truncated: the model hit its output token limit "
                        f"(finish_reason={raw_finish}). The answer is incomplete."
                    )
                    text = assistant_msg.content
                    if text:
                        text = f"{text}\n\n[notice: {notice}]"
                    else:
                        text = f"[notice: {notice}]"
                    self._emit_notice(notice, on_notice)
                    return self._finish(
                        text=text,
                        finish_reason="truncated",
                        turns=turn,
                        tool_calls_count=total_tool_calls,
                        provider_finish_reason=raw_finish,
                    )
                trimmed_ans = (assistant_msg.content or "").strip()
                looks_like_tool_json = any(
                    k in trimmed_ans
                    for k in ('"name"', '"arguments"', '"tool_calls"', '"function"', '"output"')
                )
                is_stray_json = (
                    (trimmed_ans.startswith("{") and trimmed_ans.endswith("}"))
                    or trimmed_ans.startswith("```json")
                ) and looks_like_tool_json
                if is_stray_json and not _is_length_finish_reason(raw_finish):
                    if stray_json_nudges == 0 and turn < self.config.max_turns:
                        stray_json_nudges += 1
                        self._record(
                            Message(
                                role="user",
                                content=(
                                    "Do not output raw JSON. Answer the user in plain words "
                                    "based on the tool results."
                                ),
                            )
                        )
                        continue
                    assistant_msg = Message(
                        role="assistant",
                        content=(
                            "The model returned malformed JSON instead of a plain answer. "
                            "Please retry."
                        ),
                    )
                fake_tool_re = re.compile(
                    r"<tool_response>.*?</tool_response>|<tool_call>.*?</tool_call>|"
                    r"^\s*Running tests\.\.\.[^\n]*(?:\n(?!\s*\n)[^\n]*)*",
                    re.MULTILINE | re.DOTALL,
                )
                has_fake_tool = (
                    "<tool_response>" in (assistant_msg.content or "")
                    or "<tool_call>" in (assistant_msg.content or "")
                    or bool(re.search(r"(?m)^\s*Running tests\.\.\.", assistant_msg.content or ""))
                )
                if has_fake_tool and not _is_length_finish_reason(raw_finish):
                    if fake_tool_nudges == 0 and turn < self.config.max_turns:
                        fake_tool_nudges += 1
                        self._record(
                            Message(
                                role="user",
                                content=(
                                    "Do not write tool output yourself; use only real tool results."
                                ),
                            )
                        )
                        continue
                    cleaned_fake = fake_tool_re.sub("", assistant_msg.content or "").strip()
                    assistant_msg = Message(
                        role="assistant",
                        content=cleaned_fake or "Done.",
                    )
                if grounding_nudges == 0 and turn < self.config.max_turns:
                    ans = assistant_msg.content
                    has_code_or_desc = ("```" in ans) or bool(
                        re.search(
                            r"\b(def |class |function |import |prints |returns |contains )\b",
                            ans,
                        )
                    )
                    if has_code_or_desc:
                        missing_file = None
                        for cand in re.findall(
                            r"\b[\w./-]+\.(?:py|ts|tsx|js|jsx|json|toml|md|txt|html|css|go|rs)\b",
                            ans,
                        ):
                            cand_norm = cand.replace("\\", "/")
                            cand_base = Path(cand_norm).name
                            if cand_norm in read_files_in_turn or cand_base in read_files_in_turn:
                                continue
                            try:
                                resolved_c = (self.workspace_root / cand_norm).resolve()
                                rel_c = resolved_c.relative_to(self.workspace_root.resolve())
                                if (
                                    resolved_c.is_file()
                                    and rel_c.parts
                                    and rel_c.parts[0].lower() != ".butter"
                                ):
                                    missing_file = rel_c.as_posix()
                                    break
                            except (OSError, ValueError):
                                continue
                        if missing_file is not None:
                            grounding_nudges += 1
                            self._record(
                                Message(
                                    role="user",
                                    content=(
                                        f"You have not read {missing_file}. "
                                        "Call read_file first."
                                    ),
                                )
                            )
                            continue
                prompt_has_action = _is_action_request(user_prompt)
                ans_now = assistant_msg.content or ""
                has_code_or_claim = ("```" in ans_now) or bool(
                    re.search(
                        r"(?i)\b(?:i created|i wrote|i ran|created|defined|pytest failed)\b",
                        ans_now,
                    )
                )
                no_action_tools = (
                    self.config.allowed_existing_write_files is None
                    and prompt_has_action
                    and not action_tool_ran
                    and has_code_or_claim
                    and not _is_length_finish_reason(raw_finish)
                )
                if (
                    no_action_tools
                    and action_without_tools_nudges == 0
                    and turn < self.config.max_turns
                ):
                    action_without_tools_nudges += 1
                    self._record(
                        Message(
                            role="user",
                            content=(
                                "You did not call any tool. Do the task now by calling "
                                "write_file, edit_file or run_command; do not describe steps "
                                "or paste code in the chat."
                            ),
                        )
                    )
                    continue
                is_chat_action = (
                    self.config.allowed_existing_write_files is None
                    and prompt_has_action
                    and not _is_length_finish_reason(raw_finish)
                )
                wants_run = bool(
                    re.search(
                        r"\b(?:run|runs|running|execute|executes|executing|pytest|unittest)\b",
                        user_prompt,
                        re.IGNORECASE,
                    )
                )
                wants_fix = bool(re.search(r"\bfix\w*\b", user_prompt, re.IGNORECASE))
                missing_run = is_chat_action and wants_run and not ran_cmd_in_run
                missing_fix = (
                    is_chat_action
                    and wants_fix
                    and last_cmd_exit_code is not None
                    and last_cmd_exit_code != 0
                    and not edited_after_failed_cmd
                )
                has_future_intent = bool(
                    re.search(
                        r"(?im)\b(?:let's|i will|i'll)\b|^\s*(?:now|next\b|plan:)",
                        ans_now,
                    )
                )
                if (
                    self.config.allowed_existing_write_files is None
                    and _is_read_only_question(user_prompt)
                    and not _is_length_finish_reason(raw_finish)
                    and has_future_intent
                    and read_tools_ran < 2
                    and readonly_nudges == 0
                    and turn < self.config.max_turns
                ):
                    readonly_nudges += 1
                    self._record(
                        Message(
                            role="user",
                            content="Call read_file now, then answer the question.",
                        )
                    )
                    continue
                if (
                    (missing_run or missing_fix)
                    and has_future_intent
                    and unfinished_nudges < 2
                    and turn < self.config.max_turns
                ):
                    unfinished_nudges += 1
                    self._record(
                        Message(
                            role="user",
                            content=(
                                "You stopped early. Continue with the next step now by "
                                "calling the tool; do not describe it."
                            ),
                        )
                    )
                    continue
                clean_log = [t.strip().rstrip(";") for t in truth_log[-5:] if t and t.strip()]
                final_out = assistant_msg.content
                if no_action_tools:
                    fail_note = "; " + "; ".join(clean_log) if clean_log else ""
                    final_out = (
                        f"{final_out}\n\n---\nActions: none - no files were changed and no "
                        f"commands were run{fail_note}. For multi-step tasks use Plan mode."
                    )
                elif (
                    total_tool_calls > 0
                    and clean_log
                    and self.config.allowed_existing_write_files is None
                ):
                    final_out = (
                        f"{final_out}\n\n---\nActions: " + "; ".join(clean_log)
                    )
                    if last_cmd_exit_code is not None and last_cmd_exit_code != 0:
                        final_out += (
                            f"\nWarning: the last command failed (exit {last_cmd_exit_code}); "
                            "the text above may be wrong."
                        )
                if (
                    self.config.allowed_existing_write_files is None
                    and prompt_has_action
                    and written_files_in_run
                ):
                    prompt_named = [
                        Path(fn).name
                        for fn in re.findall(
                            r"\b[\w./-]+\.(?:py|ts|tsx|js|jsx|json|toml|md|txt|html|css|go|rs)\b",
                            user_prompt,
                        )
                    ]
                    written_bases = list(
                        dict.fromkeys(Path(w).name for w in written_files_in_run)
                    )
                    missing_named = list(
                        dict.fromkeys(fn for fn in prompt_named if fn not in written_bases)
                    )
                    if missing_named and ("---" in final_out or total_tool_calls > 0):
                        if "\n\n---\n" not in final_out:
                            final_out += "\n\n---"
                        final_out += (
                            f"\nNote: you named {', '.join(missing_named)} but it was not "
                            f"written; {', '.join(written_bases)} was written."
                        )
                if (missing_run or missing_fix) and not no_action_tools:
                    nd_parts: list[str] = []
                    if missing_run:
                        nd_parts.append("you asked to run the tests but no command was run")
                    if missing_fix:
                        nd_parts.append(
                            "you asked to fix the failure but no file was edited "
                            "after the failed command"
                        )
                    final_out += "\nNot done: " + "; ".join(nd_parts) + "."
                return self._finish(
                    text=final_out,
                    finish_reason="done",
                    turns=turn,
                    tool_calls_count=total_tool_calls,
                    provider_finish_reason=raw_finish,
                )

            # 3. Dispatch tool calls through the ToolExecutor pipeline
            calls_to_execute = assistant_msg.tool_calls[
                : self.config.max_calls_per_turn
            ]
            turn_results: list[tuple[ToolCall, ToolResult]] = []

            for call in calls_to_execute:
                call_signature = (
                    call.name,
                    json.dumps(call.arguments, sort_keys=True, default=str),
                )
                if call_signature == last_call_signature:
                    consecutive_identical += 1
                else:
                    last_call_signature = call_signature
                    consecutive_identical = 1

                if consecutive_identical >= self.config.max_repeated_halt:
                    return self._finish(
                        text=(
                            f"Stopped after {consecutive_identical} identical consecutive calls "
                            f"to '{call.name}'."
                        ),
                        finish_reason="stuck",
                        turns=turn,
                        tool_calls_count=total_tool_calls,
                    )

                total_tool_calls += 1
                tool_obj = self.executor.registry.get(call.name)
                call_risk = getattr(tool_obj, "risk", None) if tool_obj is not None else None
                if (
                    call.name == "memory"
                    and str(call.arguments.get("operation", "")).strip() == "recall"
                ):
                    call_risk = Risk.READ
                self._emit(
                    ToolRequested(
                        call=call,
                        risk=call_risk,
                    )
                )
                path_arg = call.arguments.get("path")
                if isinstance(path_arg, str) and path_arg and path_arg not in self._touched_paths:
                    self._touched_paths.append(path_arg)
                    if (
                        self.rules_loader is not None
                        and self.messages
                        and self.messages[0].role == "system"
                    ):
                        self.messages[0] = Message(
                            role="system", content=self.build_system_prompt()
                        )
                result = self._maybe_duplicate_read(call)
                if result is None:
                    is_remember = (
                        call.name == "memory"
                        and str(call.arguments.get("operation", "")).strip() == "remember"
                    )
                    network_disabled = self.config.offline or self.config.no_web
                    if is_remember:
                        _, invalid_remember = resolve_remember_text(call.arguments)
                    else:
                        invalid_remember = None
                    if invalid_remember:
                        # Invalid text uses no save slot and no permission prompt.
                        result = ToolResult(ok=False, output=invalid_remember)
                    elif is_remember and not self.save_limiter.attempt():
                        # Limit check runs before the permission prompt (no prompt for save 4+).
                        result = ToolResult(ok=False, output=SAVE_LIMIT_MESSAGE)
                    elif (
                        network_disabled
                        and tool_obj is not None
                        and getattr(tool_obj, "risk", None) == Risk.NETWORK
                    ):
                        mode_label = "--offline" if self.config.offline else "--no-web"
                        result = ToolResult(
                            ok=False,
                            output=(
                                f"Network tool '{call.name}' is disabled in this session "
                                f"({mode_label})."
                            ),
                        )
                    elif (
                        call.name == "memory"
                        and str(call.arguments.get("operation", "")).strip() == "recall"
                        and recall_count_this_turn >= 1
                    ):
                        result = ToolResult(
                            ok=False,
                            output=(
                                "Only one memory recall is allowed per turn; "
                                "use the recalled facts above."
                            ),
                        )
                        self._emit(ToolFinished(call=call, result=result))
                    elif (
                        is_remember
                        and used_web_in_run
                        and not any(
                            kw in user_prompt.lower()
                            for kw in ("remember", "save to memory", "save this fact", "save fact")
                        )
                    ):
                        result = ToolResult(
                            ok=False,
                            output=(
                                "Do not save web-derived facts to memory automatically; "
                                "only save when the user explicitly asks."
                            ),
                        )
                        self._emit(ToolFinished(call=call, result=result))
                    elif (
                        self.config.allowed_existing_write_files is not None
                        and call.name in ("write_file", "edit_file")
                        and isinstance(call.arguments.get("path"), str)
                    ):
                        target_chk = (self.workspace_root / str(call.arguments["path"])).resolve()
                        eff_allowed = self.config.allowed_existing_write_files | run_allowed_files
                        if (
                            target_chk.exists()
                            and target_chk.name not in eff_allowed
                        ):
                            allowed_s = ", ".join(sorted(self.config.allowed_existing_write_files))
                            result = ToolResult(
                                ok=False,
                                output=(
                                    f"This step is for {allowed_s}; "
                                    f"{target_chk.name} was not part of it."
                                ),
                            )
                            self._emit(ToolFinished(call=call, result=result))
                        else:
                            t_tool_start = time.perf_counter()
                            result = self.executor.run(call)
                    elif (
                        _is_length_finish_reason(chat_response.finish_reason)
                        and call.name in ("write_file", "edit_file", "run_command")
                    ):
                        cutoff_msg = (
                            "Your output was cut off. Send a shorter command."
                            if call.name == "run_command"
                            else (
                                "Your output was cut off. Write the file in smaller parts "
                                "(skeleton first, then add functions with edit_file)."
                            )
                        )
                        result = ToolResult(ok=False, output=cutoff_msg)
                        self._emit(ToolFinished(call=call, result=result))
                    else:
                        self._emit(
                            ProviderHeartbeat(
                                stage="running tool",
                                elapsed_s=0,
                                model=call.name,
                            )
                        )
                        t_tool_ms = 0
                        cmd_key = (
                            str(call.arguments.get("command", "")).strip(),
                            str(self.workspace_root),
                        )
                        call_cache_key = (
                            call.name,
                            json.dumps(call.arguments, sort_keys=True, default=str),
                        )
                        if (
                            call.name in ("write_file", "edit_file")
                            and call_cache_key in step_call_cache
                            and step_call_cache[call_cache_key][1] == write_generation
                        ):
                            prev_res = step_call_cache[call_cache_key][0]
                            result = ToolResult(
                                ok=prev_res.ok,
                                output=(
                                    prev_res.output.rstrip()
                                    + "\nAlready done; go to the next step"
                                ),
                                changed_files=[],
                            )
                        elif (
                            call.name == "run_command"
                            and cmd_key in step_cmd_cache
                            and step_cmd_cache[cmd_key][1] == write_generation
                        ):
                            prev_res = step_cmd_cache[cmd_key][0]
                            result = ToolResult(
                                ok=prev_res.ok,
                                output=(
                                    prev_res.output.rstrip()
                                    + "\nAlready run; no files changed since\n"
                                    + "Already done; go to the next step"
                                ),
                                changed_files=prev_res.changed_files,
                            )
                        else:
                            t_tool_start = time.perf_counter()
                            result = self.executor.run(call)
                            t_tool_ms = int((time.perf_counter() - t_tool_start) * 1000)
                            if call.name in ("web_search", "fetch_url") and result.ok:
                                used_web_in_run = True
                            if (
                                call.name == "memory"
                                and str(call.arguments.get("operation", "")).strip() == "recall"
                            ):
                                recall_count_this_turn += 1
                            if (
                                call.name in ("write_file", "edit_file")
                                and result.ok
                                and result.changed_files
                            ):
                                write_generation += 1
                            if call.name in (
                                "read_file",
                                "get_file_outline",
                                "write_file",
                                "edit_file",
                            ) and result.ok:
                                p_arg = call.arguments.get("path")
                                if isinstance(p_arg, str) and p_arg.strip():
                                    p_clean = p_arg.strip().replace("\\", "/")
                                    read_files_in_turn.add(p_clean)
                                    read_files_in_turn.add(Path(p_clean).name)
                            if call.name == "search_files" and result.ok:
                                for _sf in re.findall(
                                    r"\b[\w./-]+\.(?:py|ts|tsx|js|jsx|json|toml|md|txt|html|css|go|rs)\b",
                                    str(result.output),
                                ):
                                    read_files_in_turn.add(_sf.replace("\\", "/"))
                                    read_files_in_turn.add(Path(_sf).name)
                            if call.name in (
                                "list_files",
                                "read_file",
                                "search_files",
                                "get_file_outline",
                            ) and result.ok:
                                read_tools_ran += 1
                            if call.name == "write_file":
                                _wname = Path(
                                    str(
                                        (result.changed_files[0] if result.changed_files else "")
                                        or call.arguments.get("path", "file")
                                    )
                                ).name
                                if result.ok and result.changed_files:
                                    truth_log.append(f"wrote {_wname}")
                                elif not result.ok:
                                    truth_log.append(f"failed write {_wname}")
                            elif call.name == "edit_file":
                                _ename = Path(
                                    str(
                                        (result.changed_files[0] if result.changed_files else "")
                                        or call.arguments.get("path", "file")
                                    )
                                ).name
                                if result.ok and result.changed_files:
                                    truth_log.append(f"edited {_ename}")
                                elif not result.ok:
                                    truth_log.append(f"failed edit {_ename}")
                            elif call.name == "run_command":
                                _cmd_s = str(call.arguments.get("command", "")).strip()[:40]
                                _ec_m = re.search(r"Exit code:\s*(-?\d+)", str(result.output))
                                _ec = int(_ec_m.group(1)) if _ec_m else 1
                                last_cmd_exit_code = _ec
                                ran_cmd_in_run = True
                                if _ec != 0:
                                    edited_after_failed_cmd = False
                                truth_log.append(f"ran `{_cmd_s}` -> exit {_ec}")
                                if result.ok:
                                    action_tool_ran = True
                            if call.name in ("write_file", "edit_file") and result.ok:
                                action_tool_ran = True
                                if result.changed_files:
                                    written_files_in_run.extend(result.changed_files)
                                if last_cmd_exit_code is not None and last_cmd_exit_code != 0:
                                    edited_after_failed_cmd = True
                                step_call_cache[call_cache_key] = (result, write_generation)
                                p_arg = call.arguments.get("path")
                                if isinstance(p_arg, str) and p_arg.strip():
                                    run_allowed_files.add(Path(p_arg.strip()).name)
                            if call.name == "run_command" and (
                                not result.ok
                                or (
                                    "Exit code:" in str(result.output)
                                    and "Exit code: 0" not in str(result.output)
                                )
                            ):
                                for _mf in re.findall(
                                    r"[\w./-]+\.(?:py|ts|tsx|js|jsx|json|toml|md)\b",
                                    str(result.output),
                                ):
                                    run_allowed_files.add(Path(_mf).name)
                            if call.name == "run_command":
                                step_cmd_cache[cmd_key] = (result, write_generation)
                        if self.audit_logger is not None:
                            t_ctx = getattr(self.audit_logger, "_trace_ctx", None) or {}
                            t_run = t_ctx.get("run_id") or getattr(
                                self.audit_logger, "session_id", ""
                            )
                            self.audit_logger.log_event(
                                "tool_timing",
                                {
                                    "run_id": t_run,
                                    "step": t_ctx.get("step", 0),
                                    "role": t_ctx.get("role", "agent"),
                                    "turn": turn,
                                    "tool": call.name,
                                    "duration_ms": t_tool_ms,
                                    "ok": result.ok,
                                },
                            )
                        if (
                            call.name == "run_command"
                            and result.ok
                            and result.output.startswith("Exit code: ")
                            and not result.output.startswith("Exit code: 0\n")
                            and not result.output.strip() == "Exit code: 0"
                        ):
                            from butter.agent.profiles import triage_command_failure

                            triage = triage_command_failure(result.output)
                            result = ToolResult(
                                ok=result.ok,
                                output=result.output.rstrip(),
                                changed_files=result.changed_files,
                            )
                            setattr(result, "_model_output", triage)
                        self._record_read_cache(call, result)
                        if (
                            not result.ok
                            and "file changed on disk since last read" in result.output
                        ):
                            self._invalidate_read_cache(call)
                        self._record_plan_items(call, result)

                self._emit(ToolFinished(call=call, result=result))
                if on_tool_activity is not None:
                    on_tool_activity(call, result)

                if (
                    not result.ok
                    and self.executor.audit_log
                    and self.executor.audit_log[-1].decision is not None
                    and self.executor.audit_log[-1].decision.stop_task
                ):
                    self._record(
                        Message(
                            role="tool",
                            content=result.output,
                            tool_call_id=call.id,
                            tool_name=call.name,
                            meta={"ok": False},
                        )
                    )
                    return self._finish(
                        text="Stopped by user at permission prompt.",
                        finish_reason="cancelled",
                        turns=turn,
                        tool_calls_count=total_tool_calls,
                    )

                tool_content = getattr(result, "_model_output", None) or result.output
                was_denied = bool(
                    not result.ok
                    and self.executor.audit_log
                    and self.executor.audit_log[-1].decision is not None
                    and not self.executor.audit_log[-1].decision.allowed
                )
                if was_denied:
                    denial_count = consecutive_denials_by_tool.get(call.name, 0) + 1
                    consecutive_denials_by_tool[call.name] = denial_count
                    if denial_count >= 2:
                        escalation = (
                            f"ESCALATED DENIAL (attempt {denial_count}): "
                            f"'{call.name}' was denied again. Do NOT retry with slight "
                            "argument changes; stop or choose a different approach."
                        )
                        tool_content = (
                            f"{tool_content}\n\n{escalation}" if tool_content else escalation
                        )
                elif result.ok:
                    consecutive_denials_by_tool.pop(call.name, None)

                if consecutive_identical >= self.config.max_repeated_calls:
                    repeat_hint = (
                        f"You have already called {call.name} with these exact arguments "
                        f"{consecutive_identical} times with the same result. "
                        "Try a different approach or conclude."
                    )
                    tool_content = (
                        f"{tool_content}\n\n{repeat_hint}" if tool_content else repeat_hint
                    )

                # Append tool result message
                tool_msg = Message(
                    role="tool",
                    content=tool_content,
                    tool_call_id=call.id,
                    tool_name=call.name,
                    meta={"ok": result.ok},
                )
                self._record(tool_msg)

                # Track failure count and same-failure loop breaker
                if not result.ok:
                    consecutive_failures += 1
                    stuck_same = self.loop_breaker.observe(
                        call.name,
                        result.error_class,
                        path_from_args(call.arguments),
                    )
                    self.loop_breaker.record_step(result.ladder_step)
                    if stuck_same:
                        return self._finish(
                            text=self.loop_breaker.reason(),
                            finish_reason="stuck",
                            turns=turn,
                            tool_calls_count=total_tool_calls,
                        )
                else:
                    consecutive_failures = 0
                    self.loop_breaker.reset()

                turn_results.append((call, result))
                if (
                    consecutive_failures >= self.config.max_failures
                    or consecutive_denials_by_tool.get(call.name, 0) >= self.config.max_failures
                ):
                    return self._finish(
                        text=(
                            f"Stopped after {self.config.max_failures} failed tool calls. "
                            f"Last error: {result.output}"
                        ),
                        finish_reason="stuck",
                        turns=turn,
                        tool_calls_count=total_tool_calls,
                    )

            if self.config.skip_post_tool_summary and turn_results:
                all_ok = all(r.ok for _, r in turn_results)
                has_write = any(c.name in ("write_file", "edit_file") for c, _ in turn_results)
                cmd_results = [r for c, r in turn_results if c.name == "run_command"]
                cmd_ok = bool(cmd_results) and all(
                    r.ok and ("Exit code: 0" in r.output) for r in cmd_results
                )
                cmd_failed = bool(cmd_results) and not cmd_ok
                wants_run = bool(
                    re.search(r"\b(run|test|pytest|unittest)\b", user_prompt, re.I)
                )
                if all_ok and not cmd_failed and (cmd_ok or (has_write and not wants_run)):
                    summaries = [
                        (r.output.splitlines()[0] if r.output else f"{c.name} ok")
                        for c, r in turn_results
                    ]
                    return self._finish(
                        text="Done: " + "; ".join(summaries),
                        finish_reason="stop",
                        turns=turn,
                        tool_calls_count=total_tool_calls,
                    )

        # 4. Reached max turns limit
        return self._finish(
            text=f"Reached the {self.config.max_turns}-turn limit. Say 'continue' to keep going.",
            finish_reason="turn_limit",
            turns=self.config.max_turns,
            tool_calls_count=total_tool_calls,
        )
