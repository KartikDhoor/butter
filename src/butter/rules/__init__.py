"""Rules discovery, parsing, precedence, and budget management (Session 3.2)."""

from butter.rules.loader import (
    DEFAULT_RULES_BUDGET_TOKENS,
    DroppedRule,
    Rule,
    RulesLoader,
    RulesReport,
    format_rules_report,
    parse_front_matter,
)

__all__ = [
    "DEFAULT_RULES_BUDGET_TOKENS",
    "DroppedRule",
    "Rule",
    "RulesLoader",
    "RulesReport",
    "format_rules_report",
    "parse_front_matter",
]
