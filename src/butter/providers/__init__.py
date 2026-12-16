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
from butter.providers.cloud import (
    DEFAULT_LOCAL_OPENAI_BASE_URL,
    GEMINI_BASE_URL,
    GEMINI_DEFAULT_MODEL,
    default_base_url,
    default_model,
    is_openai_compat_provider,
    requires_api_key,
)
from butter.providers.fake import FakeProvider, RecordedCall
from butter.providers.keys import ResolvedKey, key_env_var, resolve_api_key
from butter.providers.ollama import (
    OllamaConnectionError,
    OllamaModelNotFoundError,
    OllamaProvider,
)
from butter.providers.openai_compat import OpenAICompatProvider
from butter.providers.presets import PRESET_ALIASES, PRESETS, ModelPreset, lookup_preset

__all__ = [
    "DEFAULT_LOCAL_OPENAI_BASE_URL",
    "GEMINI_BASE_URL",
    "GEMINI_DEFAULT_MODEL",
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
    "default_base_url",
    "default_model",
    "is_openai_compat_provider",
    "key_env_var",
    "lookup_preset",
    "requires_api_key",
    "resolve_api_key",
]
