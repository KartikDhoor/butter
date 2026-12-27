"""Cloud provider defaults and selection helpers (Part 2 Section 9.1).

Gemini and the other cloud providers share the OpenAI-compatible adapter
(Part 3 Section 11.3). Provider-specific defaults live here so the CLI and
the provider-parity tests build the same configuration.
"""

from __future__ import annotations

GEMINI_BASE_URL = "https://generativelanguage.googleapis.com/v1beta/openai/"
GEMINI_DEFAULT_MODEL = "gemini-3.5-flash-lite"
DEFAULT_LOCAL_OPENAI_BASE_URL = "http://localhost:11434/v1"
LLAMA_DEFAULT_BASE_URL = "http://127.0.0.1:8080/v1"
DEEPSEEK_BASE_URL = "https://api.deepseek.com/v1"
DEEPSEEK_DEFAULT_MODEL = "deepseek-chat"


def llama_default_base_url() -> str:
    """Return the fallback base URL for an attached `llama-server`."""
    return LLAMA_DEFAULT_BASE_URL

PROVIDER_BASE_URLS: dict[str, str] = {
    "gemini": GEMINI_BASE_URL,
    "deepseek": DEEPSEEK_BASE_URL,
    "llama": LLAMA_DEFAULT_BASE_URL,
}

PROVIDER_DEFAULT_MODELS: dict[str, str] = {
    "gemini": GEMINI_DEFAULT_MODEL,
    "deepseek": DEEPSEEK_DEFAULT_MODEL,
}

OPENAI_COMPAT_PROVIDERS: frozenset[str] = frozenset(
    {"openai", "custom", "lmstudio", "vllm", "gemini", "deepseek", "llama"}
)

KEY_REQUIRED_PROVIDERS: frozenset[str] = frozenset({"gemini", "deepseek"})


def is_openai_compat_provider(provider_name: str) -> bool:
    """Return True when `provider_name` uses the OpenAI-compatible adapter."""
    return provider_name.strip().lower() in OPENAI_COMPAT_PROVIDERS


def default_base_url(provider_name: str) -> str | None:
    """Return the built-in base URL for `provider_name`, or None if none is defined."""
    return PROVIDER_BASE_URLS.get(provider_name.strip().lower())


def default_model(provider_name: str) -> str | None:
    """Return the built-in default model for `provider_name`, or None if none is defined."""
    return PROVIDER_DEFAULT_MODELS.get(provider_name.strip().lower())


def requires_api_key(provider_name: str) -> bool:
    """Return True when `provider_name` must have an API key to run."""
    return provider_name.strip().lower() in KEY_REQUIRED_PROVIDERS
