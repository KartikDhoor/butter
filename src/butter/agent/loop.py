"""Agent loop orchestrating the reason-act cycle between provider and tool executor."""

from __future__ import annotations

import json
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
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
from butter.tools.executor import ToolExecutor
from butter.ui.events import (
    ContextNotice,
    Event,
    EventBus,
    ProviderCallFinished,
    ProviderCallStarted,
    TaskFinished,
    ThinkingDelta,
    ToolFinished,
    ToolRequested,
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
    compaction_trigger_ratio: float = DEFAULT_COMPACTION_TRIGGER_RATIO
    compaction_keep_turns: int = DEFAULT_COMPACTION_KEEP_TURNS
    short_descriptions: bool = True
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
    ) -> None:
        self.provider = provider
        self.executor = executor
        self.on_message = on_message
        self.event_bus = event_bus if event_bus is not None else EventBus()
        self.mcp_manager = mcp_manager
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

    def _visible_tools(self) -> list[Any]:
        """Return tools permitted for exposure to the model in the active mode."""
        policy_mode = getattr(self.executor.policy, "mode", "ask")
        mode = policy_mode if isinstance(policy_mode, str) else "ask"
        online_off = self.config.offline or self.config.no_web
        tools = list(self.executor.registry.for_model(mode=mode, offline=online_off))
        filter_fn = getattr(self.executor.policy, "filter_tools", None)
        if callable(filter_fn):
            return list(filter_fn(tools))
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
        )
        if self._sys_prompt_cache is not None and self._sys_prompt_cache[0] == cache_key:
            return self._sys_prompt_cache[1]

        base = build_system_prompt(
            workspace_root=self.workspace_root,
            tools=self._visible_tools(),
            short_tool_descriptions=self.config.short_descriptions,
        )
        parts = [base]
        if self.rules_loader is not None:
            rules_text, _ = self.rules_loader.render(touched_paths=self._touched_paths)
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
    ) -> Any | None:
        """Call provider.chat, retrying 429/transient 503 with bounded backoff.

        Returns None when cancellation happens during a wait.
        """
        attempt = 0
        while True:
            try:
                return self.provider.chat(
                    messages=messages,
                    tools=tools,
                    on_delta=on_delta,
                    cancel=cancel_event,
                )
            except (RateLimited, ProviderUnavailable) as exc:
                retryable = getattr(exc, "retryable", True)
                if not retryable or attempt >= self.config.retry_max_retries:
                    raise
                attempt += 1
                retry_after = getattr(exc, "retry_after", None)
                if isinstance(retry_after, (int, float)) and retry_after >= 0:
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

    def run(
        self,
        user_prompt: str,
        reset: bool = True,
        cancel_event: threading.Event | None = None,
        on_tool_activity: Callable[[ToolCall, ToolResult], None] | None = None,
        on_delta: Callable[[str], None] | None = None,
        on_notice: Callable[[str], None] | None = None,
    ) -> AgentResult:
        """Execute one user task and flush memory hygiene state in a finally block."""
        self.save_limiter.begin_task()
        self.hit_tracker.begin_task()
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
        self._record(Message(role="user", content=user_prompt))

        tools: list[Any] = self._visible_tools()
        consecutive_failures = 0
        consecutive_denials_by_tool: dict[str, int] = {}
        consecutive_identical = 0
        last_call_signature: tuple[str, str] | None = None
        total_tool_calls = 0

        for turn in range(1, self.config.max_turns + 1):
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
                trigger_ratio=self.config.compaction_trigger_ratio,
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

            stream_filter = _ToolCallStreamBuffer(_emit_delta)
            self._emit(ProviderCallStarted())
            try:
                chat_response = self._chat_with_retry(
                    messages=prompt_messages,
                    tools=tools,
                    on_delta=stream_filter.on_delta,
                    cancel_event=cancel_event,
                    on_notice=on_notice,
                )
            finally:
                self._emit(ProviderCallFinished())
            if chat_response is None:
                return self._finish(
                    text="Cancelled.",
                    finish_reason="cancelled",
                    turns=turn,
                    tool_calls_count=total_tool_calls,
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
                return self._finish(
                    text=assistant_msg.content,
                    finish_reason="done",
                    turns=turn,
                    tool_calls_count=total_tool_calls,
                    provider_finish_reason=raw_finish,
                )

            # 3. Dispatch tool calls through the ToolExecutor pipeline
            calls_to_execute = assistant_msg.tool_calls[
                : self.config.max_calls_per_turn
            ]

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
                    else:
                        result = self.executor.run(call)
                        self._record_read_cache(call, result)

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

                tool_content = result.output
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

                # Track failure count
                if not result.ok:
                    consecutive_failures += 1
                else:
                    consecutive_failures = 0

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

        # 4. Reached max turns limit
        return self._finish(
            text=f"Reached the {self.config.max_turns}-turn limit. Say 'continue' to keep going.",
            finish_reason="turn_limit",
            turns=self.config.max_turns,
            tool_calls_count=total_tool_calls,
        )
