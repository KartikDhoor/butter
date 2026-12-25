"""Butter project memory package (Sessions 4.9 and 7.1+)."""

from __future__ import annotations

from butter.memory.index import MemoryIndex, MemorySearchResult, ReindexStats
from butter.memory.legacy import (
    CHARS_PER_TOKEN,
    FILE_HEADER,
    LABEL,
    MAX_FACT_CHARS,
    MAX_PROMPT_TOKENS,
    MEMORY_RELATIVE,
    SOFT_FACT_CAP,
    MemoryError,
    MemoryFact,
    MemoryStore,
    estimate_tokens,
    format_memory_list,
    is_fact_line,
    is_memory_path,
    normalize_fact,
)
from butter.memory.store import Fact, MarkdownMemoryStore

__all__ = [
    "CHARS_PER_TOKEN",
    "FILE_HEADER",
    "Fact",
    "LABEL",
    "MAX_FACT_CHARS",
    "MAX_PROMPT_TOKENS",
    "MEMORY_RELATIVE",
    "MarkdownMemoryStore",
    "MemoryError",
    "MemoryFact",
    "MemoryIndex",
    "MemorySearchResult",
    "MemoryStore",
    "ReindexStats",
    "SOFT_FACT_CAP",
    "estimate_tokens",
    "format_memory_list",
    "is_fact_line",
    "is_memory_path",
    "normalize_fact",
]
