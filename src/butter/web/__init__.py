"""Web search backends, setup assistant, and context discipline (Phase 8 Block F)."""

from butter.web.budget import WebTaskBudget, demote_old_web_results
from butter.web.searxng import (
    MAX_QUERY_CHARS,
    MAX_RESPONSE_BYTES,
    SearxngBackend,
    SearxngError,
    validate_search_query,
    validate_searxng_url,
)
from butter.web.setup import (
    generate_searxng_settings,
    searxng_setup_instructions,
    test_searxng_instance,
    web_capabilities_path,
    write_searxng_config,
)

__all__ = [
    "MAX_QUERY_CHARS",
    "MAX_RESPONSE_BYTES",
    "SearxngBackend",
    "SearxngError",
    "WebTaskBudget",
    "demote_old_web_results",
    "generate_searxng_settings",
    "searxng_setup_instructions",
    "test_searxng_instance",
    "validate_search_query",
    "validate_searxng_url",
    "web_capabilities_path",
    "write_searxng_config",
]
