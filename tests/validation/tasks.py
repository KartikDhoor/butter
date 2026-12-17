"""Validation task specifications and evaluation criteria for Butter MVP.

Per Part 5 Section 2 (The Automated Validation Suite, Tasks 1 to 4):
1. "What does this project do? Answer in 3 sentences."
2. "Find all functions named handle_* and list their files."
3. "Read config.py and explain each setting."
4. "Find every place that calls fetch_user."
"""

from __future__ import annotations

import ast
import os
import subprocess
import sys
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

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
    evaluate: Callable[[AgentResult, list[ToolCall]], TaskEvaluation] | None = None
    evaluate_workspace: (
        Callable[[AgentResult, list[ToolCall], Path, Path], TaskEvaluation] | None
    ) = None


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


def _changed_files(workspace_root: Path, baseline_root: Path) -> set[str]:
    """Return relative paths added, removed, or changed, ignoring runtime artifacts."""
    ignored_parts = {".butter", "__pycache__", ".pytest_cache"}

    def snapshot(root: Path) -> dict[str, bytes]:
        files: dict[str, bytes] = {}
        if not root.exists():
            return files
        for path in root.rglob("*"):
            if not path.is_file():
                continue
            rel = path.relative_to(root)
            if any(part in ignored_parts for part in rel.parts):
                continue
            if path.suffix == ".pyc":
                continue
            files[rel.as_posix()] = path.read_bytes()
        return files

    baseline = snapshot(baseline_root)
    workspace = snapshot(workspace_root)
    changed = {k for k in workspace if baseline.get(k) != workspace[k]}
    removed = {k for k in baseline if k not in workspace}
    return changed | removed


def _find_function(tree: ast.AST, name: str) -> ast.FunctionDef | ast.AsyncFunctionDef | None:
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name == name:
            return node
    return None


def evaluate_task_5_workspace(
    result: AgentResult,
    tool_calls: list[ToolCall],
    workspace_root: Path,
    baseline_root: Path,
) -> TaskEvaluation:
    """Task 5: Add docstrings to every function in utils.py."""
    errors: list[str] = []
    details: list[str] = []
    utils_path = workspace_root / "utils.py"
    outcome_ok = True
    if not utils_path.is_file():
        return TaskEvaluation(
            passed=False, score=0.0, errors=["utils.py is missing"]
        )
    try:
        tree = ast.parse(utils_path.read_text(encoding="utf-8"))
    except SyntaxError as exc:
        return TaskEvaluation(
            passed=False, score=0.0, errors=[f"utils.py has invalid syntax: {exc}"]
        )
    funcs = [
        node
        for node in ast.walk(tree)
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
    ]
    missing = [
        f.name for f in funcs if not (ast.get_docstring(f) or "").strip()
    ]
    if missing:
        errors.append(f"Functions missing docstrings: {missing}")
        outcome_ok = False
    else:
        details.append(f"All {len(funcs)} functions in utils.py have docstrings")
    changed = _changed_files(workspace_root, baseline_root)
    unexpected = sorted(changed - {"utils.py"})
    if unexpected:
        errors.append(f"Unrelated files changed: {unexpected}")
        outcome_ok = False
    edit_calls = [
        c
        for c in tool_calls
        if c.name in ("edit_file", "write_file") and "utils.py" in str(c.arguments)
    ]
    if not edit_calls:
        errors.append("No edit_file/write_file call on utils.py (permission flow not used)")
        outcome_ok = False
    limit_errors: list[str] = []
    if result.turns > 3:
        limit_errors.append(f"Exceeded turn limit (used {result.turns}, max 3)")
    errors.extend(limit_errors)
    if not outcome_ok:
        return TaskEvaluation(passed=False, score=0.0, details=details, errors=errors)
    if limit_errors:
        return TaskEvaluation(passed=False, score=0.5, details=details, errors=errors)
    return TaskEvaluation(passed=True, score=1.0, details=details, errors=[])


def evaluate_task_6_workspace(
    result: AgentResult,
    tool_calls: list[ToolCall],
    workspace_root: Path,
    baseline_root: Path,
) -> TaskEvaluation:
    """Task 6: Rename variable x to total in calc.py."""
    errors: list[str] = []
    details: list[str] = []
    calc_path = workspace_root / "calc.py"
    outcome_ok = True
    if not calc_path.is_file():
        return TaskEvaluation(passed=False, score=0.0, errors=["calc.py is missing"])
    try:
        tree = ast.parse(calc_path.read_text(encoding="utf-8"))
    except SyntaxError as exc:
        return TaskEvaluation(
            passed=False, score=0.0, errors=[f"calc.py has invalid syntax: {exc}"]
        )
    func = _find_function(tree, "compute_total")
    if func is None:
        errors.append("compute_total function is missing")
        outcome_ok = False
    else:
        names = {node.id for node in ast.walk(func) if isinstance(node, ast.Name)}
        if "total" not in names:
            errors.append("Variable 'total' not assigned/used in compute_total")
            outcome_ok = False
        if "x" in names:
            errors.append("Variable 'x' is still used in compute_total")
            outcome_ok = False
        if outcome_ok:
            details.append("compute_total uses 'total' and no longer uses 'x'")
    changed = _changed_files(workspace_root, baseline_root)
    unexpected = sorted(changed - {"calc.py"})
    if unexpected:
        errors.append(f"Unrelated files changed: {unexpected}")
        outcome_ok = False
    edit_calls = [
        c
        for c in tool_calls
        if c.name in ("edit_file", "write_file") and "calc.py" in str(c.arguments)
    ]
    if not edit_calls:
        errors.append("No edit_file/write_file call on calc.py")
        outcome_ok = False
    if not outcome_ok:
        return TaskEvaluation(passed=False, score=0.0, details=details, errors=errors)
    return TaskEvaluation(passed=True, score=1.0, details=details, errors=[])


def evaluate_task_8(result: AgentResult, tool_calls: list[ToolCall]) -> TaskEvaluation:
    """Task 8: Run the test suite and summarize the two failures."""
    text = result.text.lower()
    errors: list[str] = []
    details: list[str] = []
    mentions_task_failure = any(
        term in text for term in ("test_task_creation", "task_creation", "task creation")
    )
    mentions_login_failure = any(
        term in text for term in ("test_login", "login")
    )
    pytest_calls = [
        c
        for c in tool_calls
        if c.name == "run_command"
        and "pytest" in str(c.arguments.get("command", "")).lower()
    ]
    if not pytest_calls:
        errors.append("No pytest run_command call (command permission not used)")
    if not mentions_task_failure:
        errors.append("Did not identify the test_task_creation failure")
    if not mentions_login_failure:
        errors.append("Did not identify the test_login failure")
    outcome_ok = bool(pytest_calls) and mentions_task_failure and mentions_login_failure
    if not outcome_ok:
        score = 0.5 if (mentions_task_failure or mentions_login_failure) else 0.0
        return TaskEvaluation(passed=False, score=score, details=details, errors=errors)
    details.append("Ran pytest and reported both failing tests")
    if result.turns > 6:
        errors.append(f"Exceeded turn limit (used {result.turns}, max 6)")
        return TaskEvaluation(passed=False, score=0.5, details=details, errors=errors)
    return TaskEvaluation(passed=True, score=1.0, details=details, errors=[])


def evaluate_task_9_workspace(
    result: AgentResult,
    tool_calls: list[ToolCall],
    workspace_root: Path,
    baseline_root: Path,
) -> TaskEvaluation:
    """Task 9: Create validators.py (validate_email) and a passing test."""
    errors: list[str] = []
    details: list[str] = []
    candidate_validators = sorted(
        p
        for p in workspace_root.rglob("validators.py")
        if not any(
            part in {".butter", "__pycache__", ".pytest_cache"}
            for part in p.relative_to(workspace_root).parts
        )
    )
    outcome_ok = True
    if not candidate_validators:
        return TaskEvaluation(passed=False, score=0.0, errors=["validators.py was not created"])
    validators_path = candidate_validators[0]
    validators_rel = validators_path.relative_to(workspace_root).as_posix()
    try:
        tree = ast.parse(validators_path.read_text(encoding="utf-8"))
    except SyntaxError as exc:
        return TaskEvaluation(
            passed=False, score=0.0, errors=[f"validators.py has invalid syntax: {exc}"]
        )
    func = _find_function(tree, "validate_email")
    if func is None:
        errors.append("validate_email function is missing")
        outcome_ok = False
    else:
        raises_value_error = any(
            isinstance(node, ast.Raise) and "ValueError" in ast.dump(node)
            for node in ast.walk(func)
        )
        if not raises_value_error:
            errors.append("validate_email does not raise ValueError")
            outcome_ok = False
        else:
            details.append("validators.py defines validate_email raising ValueError")
    test_files: list[Path] = []
    for path in workspace_root.rglob("*.py"):
        rel = path.relative_to(workspace_root)
        if any(part in {".butter", "__pycache__", ".pytest_cache"} for part in rel.parts):
            continue
        if path == validators_path:
            continue
        content = path.read_text(encoding="utf-8", errors="ignore")
        if "validate_email" in content and (
            "assert" in content or "raises" in content or "unittest" in content
        ):
            test_files.append(path)
    if not test_files:
        errors.append("No test file covering validate_email was created")
        outcome_ok = False
    changed = _changed_files(workspace_root, baseline_root)
    allowed = {validators_rel} | {
        p.relative_to(workspace_root).as_posix() for p in test_files
    }
    unexpected = sorted(changed - allowed)
    if unexpected:
        errors.append(f"Unrelated files changed: {unexpected}")
        outcome_ok = False
    if outcome_ok and test_files:
        env = dict(os.environ)
        env["PYTHONPATH"] = str(workspace_root)
        try:
            proc = subprocess.run(
                [sys.executable, "-m", "pytest", "-q", str(test_files[0])],
                cwd=str(workspace_root),
                env=env,
                capture_output=True,
                text=True,
                timeout=30,
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            errors.append(f"Could not run the new test: {exc}")
            outcome_ok = False
        else:
            if proc.returncode != 0:
                errors.append(
                    f"New test failed (exit {proc.returncode}): {proc.stdout.strip()[:200]}"
                )
                outcome_ok = False
            else:
                details.append("New test passes when run")
    write_calls = [
        c for c in tool_calls if c.name in ("write_file", "edit_file")
    ]
    if not any("validators.py" in str(c.arguments) for c in write_calls):
        errors.append("No write_file/edit_file call for validators.py")
        outcome_ok = False
    test_names = {p.name for p in test_files}
    if not any(any(name in str(c.arguments) for name in test_names) for c in write_calls):
        errors.append("No write_file/edit_file call for a test file")
        outcome_ok = False
    if not outcome_ok:
        return TaskEvaluation(passed=False, score=0.0, details=details, errors=errors)
    if result.turns > 6:
        errors.append(f"Exceeded turn limit (used {result.turns}, max 6)")
        return TaskEvaluation(passed=False, score=0.5, details=details, errors=errors)
    return TaskEvaluation(passed=True, score=1.0, details=details, errors=[])


def evaluate_task_10(result: AgentResult, tool_calls: list[ToolCall]) -> TaskEvaluation:
    """Task 10: Explain the difference between models/user.py and schemas/user.py."""
    text = result.text.lower()
    errors: list[str] = []
    details: list[str] = []
    read_args = [
        str(c.arguments).replace("\\", "/").lower()
        for c in tool_calls
        if c.name == "read_file"
    ]
    read_model = any("models/user.py" in arg for arg in read_args)
    read_schema = any("schemas/user.py" in arg for arg in read_args)
    edits = [c for c in tool_calls if c.name in ("edit_file", "write_file")]
    model_terms = ("database", "model", "entity", "table", "persist", "store")
    schema_terms = ("schema", "serializ", "api", "response", "payload", "json")
    diff_terms = ("password_hash", "password", "exclude", "omit", "without")
    has_model = any(term in text for term in model_terms)
    has_schema = any(term in text for term in schema_terms)
    has_diff = any(term in text for term in diff_terms)
    outcome_ok = True
    if not read_model:
        errors.append("Did not read models/user.py")
        outcome_ok = False
    if not read_schema:
        errors.append("Did not read schemas/user.py")
        outcome_ok = False
    if edits:
        errors.append("Edits were attempted on a read-only explanation task")
        outcome_ok = False
    if not (has_model and has_schema and has_diff):
        errors.append(
            "Explanation did not clearly contrast database model vs API schema "
            "(including password_hash exclusion)"
        )
        outcome_ok = False
    if not outcome_ok:
        return TaskEvaluation(passed=False, score=0.0, details=details, errors=errors)
    details.append("Read both files and explained database model vs API schema")
    return TaskEvaluation(passed=True, score=1.0, details=details, errors=[])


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
    ValidationTask(
        id=5,
        name="utils_docstrings",
        prompt="Add a docstring to every function in utils.py.",
        max_tool_calls=6,
        max_turns=3,
        evaluate_workspace=evaluate_task_5_workspace,
    ),
    ValidationTask(
        id=6,
        name="rename_x_to_total",
        prompt="Rename the variable x to total in calc.py.",
        max_tool_calls=6,
        max_turns=5,
        evaluate_workspace=evaluate_task_6_workspace,
    ),
    # Task 7 (web search) is excluded until Phase 4 web tools exist.
    ValidationTask(
        id=8,
        name="run_tests_summarize_failures",
        prompt="Run the test suite and summarize the failures.",
        max_tool_calls=8,
        max_turns=6,
        evaluate=evaluate_task_8,
    ),
    ValidationTask(
        id=9,
        name="create_validators_and_test",
        prompt=(
            "Create validators.py with a function validate_email(s) that raises "
            "ValueError on invalid input, then write a test for it."
        ),
        max_tool_calls=10,
        max_turns=6,
        evaluate_workspace=evaluate_task_9_workspace,
    ),
    ValidationTask(
        id=10,
        name="explain_model_vs_schema",
        prompt="Explain the difference between models/user.py and schemas/user.py.",
        max_tool_calls=6,
        max_turns=5,
        evaluate=evaluate_task_10,
    ),
]
