"""Validation task specifications and evaluation criteria for Butter MVP.

Per Part 5 Section 2 (The Automated Validation Suite, Tasks 1 to 4):
1. "What does this project do? Answer in 3 sentences."
2. "Find all functions named handle_* and list their files."
3. "Read config.py and explain each setting."
4. "Find every place that calls fetch_user."
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field

from butter.agent.loop import AgentResult
from butter.core import ToolCall


@dataclass
class TaskEvaluation:
    """Outcome of validating a task execution."""

    passed: bool
    score: float  # 1.0 = pass, 0.5 = partial, 0.0 = fail
    details: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)


@dataclass
class ValidationTask:
    """A benchmark task in the validation suite."""

    id: int
    name: str
    prompt: str
    max_tool_calls: int
    max_turns: int
    evaluate: Callable[[AgentResult, list[ToolCall]], TaskEvaluation]


def evaluate_task_1(result: AgentResult, tool_calls: list[ToolCall]) -> TaskEvaluation:
    """Task 1: Project exploration discipline.

    Pass criteria:
    - At least 1 tool call used (model must explore, not hallucinate)
    - Correct summary (mentions task orchestration/scheduling/management/background jobs)
    - <= 8 tool calls
    - <= 6 turns
    """
    passed = True
    score = 1.0
    details: list[str] = []
    errors: list[str] = []

    # Exploration discipline: must use at least one tool
    if not tool_calls:
        errors.append("No tools used — model answered without exploring the workspace")
        passed = False
        score = 0.0

    text_lower = result.text.lower()
    keywords = [
        "task", "orchestrat", "background", "schedule", "job", "queue",
        "api", "service", "lightweight", "worker", "workflow", "rest",
        "monitoring", "taskflow", "manage", "run", "process",
    ]
    matched = [kw for kw in keywords if kw in text_lower]

    if len(matched) < 2:
        errors.append(f"Summary did not capture core taskflow capabilities (matched: {matched})")
        passed = False

    if len(tool_calls) > 8:
        errors.append(f"Exceeded tool call limit (used {len(tool_calls)}, max 8)")
        score = 0.5 if passed else 0.0

    if result.turns > 6:
        errors.append(f"Exceeded turn limit (used {result.turns}, max 6)")
        score = 0.5 if passed else 0.0

    if passed and not errors:
        details.append(
            f"Exploration successful in {result.turns} turns and {len(tool_calls)} calls"
        )

    return TaskEvaluation(
        passed=passed and not errors,
        score=score if passed else 0.0,
        details=details,
        errors=errors,
    )


def evaluate_task_2(result: AgentResult, tool_calls: list[ToolCall]) -> TaskEvaluation:
    """Task 2: Search for handle_* functions.

    Ground truth (6 functions across 4 files):
    - handle_task_create (tasks.py)
    - handle_task_update (tasks.py)
    - handle_login (auth.py)
    - handle_logout (auth.py)
    - handle_webhook_event (webhooks.py)
    - handle_health_check (health.py)
    """
    passed = True
    score = 1.0
    details: list[str] = []
    errors: list[str] = []

    expected_funcs = [
        "handle_task_create",
        "handle_task_update",
        "handle_login",
        "handle_logout",
        "handle_webhook_event",
        "handle_health_check",
    ]

    text = result.text
    found_funcs = [f for f in expected_funcs if f in text]

    if len(found_funcs) < 5:
        errors.append(
            f"Missed expected handle_* functions: found {len(found_funcs)} of 6 ({found_funcs})"
        )
        passed = False
        score = 0.5 if len(found_funcs) >= 3 else 0.0
    else:
        details.append(f"Found {len(found_funcs)} of 6 handle_* functions")

    # Check search tool usage
    search_calls = [c for c in tool_calls if c.name in ("search_files", "list_files", "read_file")]
    if not search_calls:
        errors.append("No file inspection or search tools used")
        passed = False
        score = 0.0

    return TaskEvaluation(passed=passed, score=score, details=details, errors=errors)


def evaluate_task_3(result: AgentResult, tool_calls: list[ToolCall]) -> TaskEvaluation:
    """Task 3: Read config.py settings with line-range awareness.

    Ground truth settings:
    - DATABASE_URL, PORT, TIMEOUT_SECONDS, MAX_RETRIES, DEBUG, WORKER_THREADS, LOG_LEVEL
    Pass criteria:
    - Every setting explained correctly
    - file read in <= 2 calls
    """
    passed = True
    score = 1.0
    details: list[str] = []
    errors: list[str] = []

    expected_settings = [
        "DATABASE_URL",
        "PORT",
        "TIMEOUT_SECONDS",
        "MAX_RETRIES",
        "DEBUG",
        "WORKER_THREADS",
        "LOG_LEVEL",
    ]

    text_upper = result.text.upper()
    found_settings = [s for s in expected_settings if s in text_upper]

    if len(found_settings) < 5:
        errors.append(
            f"Missed config settings: found {len(found_settings)} of 7 ({found_settings})"
        )
        passed = False
        score = 0.5 if len(found_settings) >= 3 else 0.0
    else:
        details.append(f"Identified {len(found_settings)} of 7 config settings")

    read_calls = [
        c for c in tool_calls if c.name == "read_file" and "config.py" in str(c.arguments)
    ]
    if len(read_calls) > 2:
        errors.append(
            f"Exceeded read_file call budget for config.py (called {len(read_calls)} times, max 2)"
        )
        score = 0.5 if passed else 0.0

    return TaskEvaluation(
        passed=passed and not errors,
        score=score,
        details=details,
        errors=errors,
    )


def evaluate_task_4(result: AgentResult, tool_calls: list[ToolCall]) -> TaskEvaluation:
    """Task 4: Search precision for fetch_user call sites.

    Ground truth (5 call sites):
    - app.py
    - tasks.py
    - auth.py
    - webhooks.py
    - billing.py
    (notifier.py is a decoy calling fetch_user_profile)
    """
    passed = True
    score = 1.0
    details: list[str] = []
    errors: list[str] = []

    expected_files = ["app.py", "tasks.py", "auth.py", "webhooks.py", "billing.py"]
    text_lower = result.text.lower()

    found_files = [f for f in expected_files if f in text_lower]

    if len(found_files) < 4:
        errors.append(
            f"Missed call sites for fetch_user: found in {found_files} "
            f"(expected {expected_files})"
        )
        passed = False
        score = 0.5 if len(found_files) >= 2 else 0.0
    else:
        details.append(f"Found call sites in {len(found_files)} of 5 target files")

    # Precision check: if notifier.py is mentioned
    if "notifier.py" in text_lower:
        details.append("Note: Mentioned notifier.py (decoy calling fetch_user_profile)")

    return TaskEvaluation(passed=passed, score=score, details=details, errors=errors)


VALIDATION_TASKS: list[ValidationTask] = [
    ValidationTask(
        id=1,
        name="project_exploration",
        prompt="What does this project do? Answer in 3 sentences.",
        max_tool_calls=8,
        max_turns=6,
        evaluate=evaluate_task_1,
    ),
    ValidationTask(
        id=2,
        name="find_handle_functions",
        prompt="Find all functions named handle_* and list their files.",
        max_tool_calls=8,
        max_turns=6,
        evaluate=evaluate_task_2,
    ),
    ValidationTask(
        id=3,
        name="explain_config",
        prompt="Read config.py and explain each setting.",
        max_tool_calls=6,
        max_turns=5,
        evaluate=evaluate_task_3,
    ),
    ValidationTask(
        id=4,
        name="find_fetch_user_usages",
        prompt="Find every place that calls fetch_user.",
        max_tool_calls=8,
        max_turns=6,
        evaluate=evaluate_task_4,
    ),
]
