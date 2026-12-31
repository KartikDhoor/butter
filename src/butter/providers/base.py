"""Base provider protocol and normalized types for model backends."""

from __future__ import annotations

import threading
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Literal, Protocol, runtime_checkable

from butter.core import Message


@dataclass
class Usage:
    """Token usage reported by model provider."""

    prompt_tokens: int = 0
    completion_tokens: int = 0
    total_tokens: int = 0
    cached_tokens: int = 0


@dataclass
class ChatResponse:
    """Normalized response returned by a provider."""

    message: Message
    usage: Usage | None = None
    finish_reason: str = "stop"
    metrics: dict[str, Any] | None = None


@dataclass
class Capabilities:
    """Capabilities and constraints of a model provider."""

    tool_calling: Literal["native", "unreliable", "none"]
    streaming: bool
    max_context: int
    supports_system_role: bool = True


ToolSpec = dict[str, Any]


class ProviderError(Exception):
    """Base exception for provider failures."""


class ProviderUnavailable(ProviderError):
    """Raised when the provider endpoint is unreachable or down."""

    def __init__(
        self,
        message: str,
        retry_after: float | None = None,
        retryable: bool = True,
    ) -> None:
        super().__init__(message)
        self.retry_after = retry_after
        self.retryable = retryable


class ModelNotFound(ProviderError):
    """Raised when the requested model does not exist on the provider."""


class AuthError(ProviderError):
    """Raised on authentication/authorization failure (HTTP 401/403)."""


class RateLimited(ProviderError):
    """Raised when the provider rate-limits requests (HTTP 429)."""

    def __init__(self, message: str, retry_after: float | None = None) -> None:
        super().__init__(message)
        self.retry_after = retry_after


class ContextOverflow(ProviderError):
    """Raised when the prompt exceeds the provider/model context window."""


class ResponsesExhaustedError(ProviderError):
    """Raised when a fake/scripted provider runs out of scripted responses."""


@runtime_checkable
class Provider(Protocol):
    """Protocol defining the interface for all model provider adapters."""

    name: str

    def chat(
        self,
        messages: list[Message],
        tools: list[ToolSpec] | None = None,
        on_delta: Callable[[str], None] | None = None,
        cancel: threading.Event | None = None,
    ) -> ChatResponse:
        """Send messages and optional tools to provider and return normalized response."""
        ...

    def list_models(self) -> list[str]:
        """List model identifiers available on this provider."""
        ...

    def capabilities(self) -> Capabilities:
        """Return provider capabilities (tool-calling, streaming, max context)."""
        ...
