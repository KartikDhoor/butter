"""Scripted fake provider for offline testing and verification."""

from __future__ import annotations

import threading
from collections.abc import Callable, Sequence
from dataclasses import dataclass

from butter.core import Message
from butter.providers.base import (
    Capabilities,
    ChatResponse,
    ResponsesExhaustedError,
    ToolSpec,
    Usage,
)


@dataclass
class RecordedCall:
    """Record of a single call made to a provider."""

    messages: list[Message]
    tools: list[ToolSpec] | None = None


class FakeProvider:
    """Scripted mock provider returning pre-configured responses in sequence."""

    def __init__(
        self,
        responses: Sequence[ChatResponse | Message | str] | None = None,
        name: str = "fake",
        model_name: str = "fake-model",
        capabilities: Capabilities | None = None,
        chunk_streaming: bool = False,
    ) -> None:
        self.name = name
        self.model_name = model_name
        self.chunk_streaming = chunk_streaming
        self._responses: list[ChatResponse] = []
        if responses:
            for r in responses:
                self.add_response(r)
        self._call_index: int = 0
        self.recorded_calls: list[RecordedCall] = []
        self._capabilities = capabilities or Capabilities(
            tool_calling="native",
            streaming=True,
            max_context=8192,
            supports_system_role=True,
        )

    def add_response(self, response: ChatResponse | Message | str) -> None:
        """Add a scripted response to the end of the queue."""
        if isinstance(response, str):
            chat_resp = ChatResponse(
                message=Message(role="assistant", content=response),
                usage=Usage(
                    prompt_tokens=10,
                    completion_tokens=len(response),
                    total_tokens=10 + len(response),
                ),
            )
        elif isinstance(response, Message):
            chat_resp = ChatResponse(message=response)
        elif isinstance(response, ChatResponse):
            chat_resp = response
        else:
            raise TypeError(f"Unsupported response type: {type(response)}")
        self._responses.append(chat_resp)

    @property
    def remaining_responses(self) -> int:
        """Number of unconsumed scripted responses."""
        return len(self._responses) - self._call_index

    def chat(
        self,
        messages: list[Message],
        tools: list[ToolSpec] | None = None,
        on_delta: Callable[[str], None] | None = None,
        cancel: threading.Event | None = None,
    ) -> ChatResponse:
        """Return next scripted response and record the incoming messages."""
        if cancel is not None and cancel.is_set():
            return ChatResponse(
                message=Message(role="assistant", content=""),
                finish_reason="cancelled",
            )

        # Record call (copy messages list to prevent post-call mutation)
        self.recorded_calls.append(RecordedCall(messages=list(messages), tools=tools))

        if self._call_index >= len(self._responses):
            total = len(self._responses)
            calls = len(self.recorded_calls)
            raise ResponsesExhaustedError(
                f"FakeProvider '{self.name}' has exhausted all {total} scripted responses "
                f"(call #{calls})."
            )

        response = self._responses[self._call_index]
        self._call_index += 1

        # Simulate streaming callback if requested
        if on_delta is not None and response.message.content:
            if self.chunk_streaming:
                words = response.message.content.split(" ")
                for i, word in enumerate(words):
                    if cancel is not None and cancel.is_set():
                        return ChatResponse(
                            message=Message(
                                role="assistant", content=" ".join(words[:i])
                            ),
                            finish_reason="cancelled",
                        )
                    suffix = " " if i < len(words) - 1 else ""
                    on_delta(word + suffix)
            else:
                on_delta(response.message.content)

        return response

    def complete(self, messages: list[Message]) -> Message:
        """Convenience method returning assistant message directly."""
        return self.chat(messages).message

    def list_models(self) -> list[str]:
        """Return list of supported fake models."""
        return [self.model_name]

    def capabilities(self) -> Capabilities:
        """Return provider capabilities."""
        return self._capabilities
