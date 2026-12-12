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
from butter.providers.presets import PRESET_ALIASES, PRESETS, ModelPreset, lookup_preset

__all__ = [
    "Capabilities",
    "ChatResponse",
    "FakeProvider",
    "ModelPreset",
    "OllamaConnectionError",
    "OllamaModelNotFoundError",
    "OllamaProvider",
    "PRESETS",
    "PRESET_ALIASES",
    "Provider",
    "ProviderError",
    "RecordedCall",
    "ResponsesExhaustedError",
    "ToolSpec",
    "Usage",
    "lookup_preset",
]
