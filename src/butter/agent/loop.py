"""Agent loop orchestrating the reason-act cycle between provider and tool executor."""

from __future__ import annotations

import threading
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from butter.core import Message, ToolCall, ToolResult
from butter.providers.base import Provider
from butter.tools.executor import ToolExecutor


@dataclass
class AgentConfig:
    """Configuration limits for the agent loop."""

    max_turns: int = 12
    max_calls_per_turn: int = 4
    max_failures: int = 3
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
    ) -> None:
        self.provider = provider
        self.executor = executor
        self.config = config or AgentConfig()

        if workspace_root:
            self.workspace_root = Path(workspace_root).resolve()
        elif self.executor.guard:
            self.workspace_root = self.executor.guard.root
        else:
            self.workspace_root = Path.cwd().resolve()

        self.messages: list[Message] = []

    def build_system_prompt(self) -> str:
        """Construct system prompt with Butter identity, workspace root, and tools."""
        if self.config.system_prompt_override:
            return self.config.system_prompt_override

        lines = [
            "You are Butter, an AI coding agent designed for local, focused development.",
            f"Workspace root: {self.workspace_root.as_posix()}",
            "",
            "Available tools:",
        ]
        tools = self.executor.registry.list_tools()
        for tool in tools:
            lines.append(f"- {tool.name}: {tool.description_short}")
        lines.extend(
            [
                "",
                "Guidelines:",
                "1. Explore the project using tools before proposing changes.",
                "2. Read file contents and cite line numbers when referencing code.",
                "3. Answer directly and concisely.",
            ]
        )
        return "\n".join(lines)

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
            self.messages.append(Message(role="user", content=user_prompt))

        tools: list[Any] = self.executor.registry.list_tools()
        consecutive_failures = 0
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
            chat_response = self.provider.chat(
                messages=self.messages,
                tools=tools,
                on_delta=on_delta,
                cancel=cancel_event,
            )
            assistant_msg = chat_response.message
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
                total_tool_calls += 1
                result = self.executor.run(call)

                if on_tool_activity is not None:
                    on_tool_activity(call, result)

                # Append tool result message
                tool_msg = Message(
                    role="tool",
                    content=result.output,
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

                if consecutive_failures >= self.config.max_failures:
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
