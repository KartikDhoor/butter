"""Butter model providers package."""

from butter.providers.base import (
    AuthError,
    Capabilities,
    ChatResponse,
    ContextOverflow,
    ModelNotFound,
    Provider,
    ProviderError,
    ProviderUnavailable,
    RateLimited,
    ResponsesExhaustedError,
    ToolSpec,
    Usage,
)
from butter.providers.fake import FakeProvider, RecordedCall
from butter.providers.keys import ResolvedKey, resolve_api_key
from butter.providers.ollama import (
    OllamaConnectionError,
    OllamaModelNotFoundError,
    OllamaProvider,
)
from butter.providers.openai_compat import OpenAICompatProvider
from butter.providers.presets import PRESET_ALIASES, PRESETS, ModelPreset, lookup_preset

__all__ = [
    "AuthError",
    "Capabilities",
    "ChatResponse",
    "ContextOverflow",
    "FakeProvider",
    "ModelNotFound",
    "ModelPreset",
    "OllamaConnectionError",
    "OllamaModelNotFoundError",
    "OllamaProvider",
    "OpenAICompatProvider",
    "PRESETS",
    "PRESET_ALIASES",
    "Provider",
    "ProviderError",
    "ProviderUnavailable",
    "RateLimited",
    "RecordedCall",
    "ResolvedKey",
    "ResponsesExhaustedError",
    "ToolSpec",
    "Usage",
    "lookup_preset",
    "resolve_api_key",
]
