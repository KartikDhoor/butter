"""Butter model providers package."""

from butter.providers.base import (
    Capabilities,
    ChatResponse,
    Provider,
    ProviderError,
    ResponsesExhaustedError,
    ToolSpec,
    Usage,
)
from butter.providers.fake import FakeProvider, RecordedCall
from butter.providers.ollama import (
    OllamaConnectionError,
    OllamaModelNotFoundError,
    OllamaProvider,
)

__all__ = [
    "Capabilities",
    "ChatResponse",
    "FakeProvider",
    "OllamaConnectionError",
    "OllamaModelNotFoundError",
    "OllamaProvider",
    "Provider",
    "ProviderError",
    "RecordedCall",
    "ResponsesExhaustedError",
    "ToolSpec",
    "Usage",
]
