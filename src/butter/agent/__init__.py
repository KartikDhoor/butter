"""Butter agent reason-act cycle package."""

from butter.agent.budget import (
    ContextBudgetReport,
    ContextBudgetZone,
    TokenEstimator,
    build_prompt_messages,
    compute_context_budget,
    format_context_table,
)
from butter.agent.loop import Agent, AgentConfig, AgentResult
from butter.agent.prompts import (
    SYSTEM_PROMPT_MAX_TOKENS,
    build_system_prompt,
    estimate_tokens,
)

__all__ = [
    "Agent",
    "AgentConfig",
    "AgentResult",
    "ContextBudgetReport",
    "ContextBudgetZone",
    "SYSTEM_PROMPT_MAX_TOKENS",
    "TokenEstimator",
    "build_prompt_messages",
    "build_system_prompt",
    "compute_context_budget",
    "estimate_tokens",
    "format_context_table",
]
