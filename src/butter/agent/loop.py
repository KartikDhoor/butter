"""Agent loop orchestrating the reason-act cycle between provider and tool executor."""

from __future__ import annotations

import json
import threading
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from butter.agent.budget import TokenEstimator
from butter.agent.prompts import build_system_prompt
from butter.core import Message, ToolCall, ToolResult
from butter.providers.base import Provider
from butter.tools.executor import ToolExecutor


@dataclass
class AgentConfig:
    """Configuration limits for the agent loop."""

    max_turns: int = 12
    max_calls_per_turn: int = 4
    max_failures: int = 3
    max_repeated_calls: int = 3
    max_repeated_halt: int = 4
    system_prompt_override: str | None = None


@dataclass
class AgentResult:
    """Result returned by the agent upon task completion or stoppage."""

    text: str
    finish_reason: str  # "done", "turn_limit", "stuck", "cancelled"
    turns: int
    messages: list[Message] = field(default_factory=list)
    tool_calls_count: int = 0

    def __str__(self) -> str:
        return self.text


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
    ) -> None:
        self.provider = provider
        self.executor = executor
        self.config = config or AgentConfig()
        self.rules_loader = rules_loader
        self.token_estimator = token_estimator or TokenEstimator()
        self._touched_paths: list[str] = []

        if workspace_root:
            self.workspace_root = Path(workspace_root).resolve()
        else:
            self.workspace_root = self.executor.guard.root

        self.messages: list[Message] = []

    def _visible_tools(self) -> list[Any]:
        """Return tools permitted for exposure to the model in the active mode."""
        tools = self.executor.registry.list_tools()
        filter_fn = getattr(self.executor.policy, "filter_tools", None)
        if callable(filter_fn):
            return list(filter_fn(tools))
        return tools

    def build_system_prompt(self) -> str:
        """Construct system prompt with Butter identity, workspace root, and tools."""
        if self.config.system_prompt_override:
            return self.config.system_prompt_override

        base = build_system_prompt(
            workspace_root=self.workspace_root,
            tools=self._visible_tools(),
        )
        if self.rules_loader is not None:
            rules_text, _ = self.rules_loader.render(touched_paths=self._touched_paths)
            if rules_text:
                return f"{base}\n\n{rules_text}"
        return base

    def run(
        self,
        user_prompt: str,
        reset: bool = True,
        cancel_event: threading.Event | None = None,
        on_tool_activity: Callable[[ToolCall, ToolResult], None] | None = None,
        on_delta: Callable[[str], None] | None = None,
    ) -> AgentResult:
        """Execute the reason-act loop for a user task.

        Args:
            user_prompt: The user instruction or inquiry.
            reset: Whether to start a new conversation with fresh system prompt.
            cancel_event: Optional cancellation event to abort mid-loop.

        Returns:
            AgentResult containing final text, finish reason, and history.
        """
        if reset or not self.messages:
            self.messages = [
                Message(role="system", content=self.build_system_prompt()),
                Message(role="user", content=user_prompt),
            ]
        else:
            if self.messages[0].role == "system":
                self.messages[0] = Message(role="system", content=self.build_system_prompt())
            self.messages.append(Message(role="user", content=user_prompt))

        tools: list[Any] = self._visible_tools()
        consecutive_failures = 0
        consecutive_denials_by_tool: dict[str, int] = {}
        consecutive_identical = 0
        last_call_signature: tuple[str, str] | None = None
        total_tool_calls = 0

        for turn in range(1, self.config.max_turns + 1):
            if cancel_event and cancel_event.is_set():
                return AgentResult(
                    text="Cancelled.",
                    finish_reason="cancelled",
                    turns=turn,
                    messages=list(self.messages),
                    tool_calls_count=total_tool_calls,
                )

            # 1. Call provider
            model_name = getattr(self.provider, "model", None) or self.provider.name
            estimated_prompt = self.token_estimator.estimate_messages(
                self.messages, tools=tools, model=model_name
            )
            stream_filter = _ToolCallStreamBuffer(on_delta) if on_delta is not None else None
            chat_response = self.provider.chat(
                messages=self.messages,
                tools=tools,
                on_delta=stream_filter.on_delta if stream_filter is not None else None,
                cancel=cancel_event,
            )
            if chat_response.usage is not None and chat_response.usage.prompt_tokens > 0:
                self.token_estimator.calibrate(
                    model=model_name,
                    estimated_prompt_tokens=estimated_prompt,
                    actual_prompt_tokens=chat_response.usage.prompt_tokens,
                )
            assistant_msg = chat_response.message
            if stream_filter is not None:
                stream_filter.finalize(has_tool_calls=bool(assistant_msg.tool_calls))
            self.messages.append(assistant_msg)

            if chat_response.finish_reason == "cancelled" or (
                cancel_event and cancel_event.is_set()
            ):
                return AgentResult(
                    text="Cancelled.",
                    finish_reason="cancelled",
                    turns=turn,
                    messages=list(self.messages),
                    tool_calls_count=total_tool_calls,
                )

            # 2. Check if model completed without tool calls
            if not assistant_msg.tool_calls:
                return AgentResult(
                    text=assistant_msg.content,
                    finish_reason="done",
                    turns=turn,
                    messages=list(self.messages),
                    tool_calls_count=total_tool_calls,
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
                    return AgentResult(
                        text=(
                            f"Stopped after {consecutive_identical} identical consecutive calls "
                            f"to '{call.name}'."
                        ),
                        finish_reason="stuck",
                        turns=turn,
                        messages=list(self.messages),
                        tool_calls_count=total_tool_calls,
                    )

                total_tool_calls += 1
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
                result = self.executor.run(call)

                if on_tool_activity is not None:
                    on_tool_activity(call, result)

                if (
                    not result.ok
                    and self.executor.audit_log
                    and self.executor.audit_log[-1].decision is not None
                    and self.executor.audit_log[-1].decision.stop_task
                ):
                    self.messages.append(
                        Message(
                            role="tool",
                            content=result.output,
                            tool_call_id=call.id,
                            tool_name=call.name,
                            meta={"ok": False},
                        )
                    )
                    return AgentResult(
                        text="Stopped by user at permission prompt.",
                        finish_reason="cancelled",
                        turns=turn,
                        messages=list(self.messages),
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
                self.messages.append(tool_msg)

                # Track failure count
                if not result.ok:
                    consecutive_failures += 1
                else:
                    consecutive_failures = 0

                if (
                    consecutive_failures >= self.config.max_failures
                    or consecutive_denials_by_tool.get(call.name, 0) >= self.config.max_failures
                ):
                    return AgentResult(
                        text=(
                            f"Stopped after {self.config.max_failures} failed tool calls. "
                            f"Last error: {result.output}"
                        ),
                        finish_reason="stuck",
                        turns=turn,
                        messages=list(self.messages),
                        tool_calls_count=total_tool_calls,
                    )

        # 4. Reached max turns limit
        return AgentResult(
            text=f"Reached the {self.config.max_turns}-turn limit. Say 'continue' to keep going.",
            finish_reason="turn_limit",
            turns=self.config.max_turns,
            messages=list(self.messages),
            tool_calls_count=total_tool_calls,
        )
