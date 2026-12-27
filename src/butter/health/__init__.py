"""Self-healing support for Butter (Phase 7, Block D).

`taxonomy` gives every failed tool or provider call one stable error class and
one ledger event. `ledger` keeps the queryable copy in `.butter/index.db`.
`ladder` maps a class to read-only recovery steps and a loop breaker. `doctor`
reports what is wrong and how to fix it.

Rule R-J: nothing in this package may perform WRITE, EXEC, or NETWORK actions.
"""

from __future__ import annotations

from butter.health.taxonomy import (
    DECISION_CLASSES,
    ERROR_CLASSES,
    NEXT_ACTIONS,
    FailureEvent,
    classify_provider_failure,
    classify_tool_failure,
    path_from_args,
)

__all__ = [
    "DECISION_CLASSES",
    "ERROR_CLASSES",
    "NEXT_ACTIONS",
    "FailureEvent",
    "classify_provider_failure",
    "classify_tool_failure",
    "path_from_args",
]
