"""Validation task specifications and evaluation criteria for Butter.

Per Part 5 Section 2 (The Automated Validation Suite), the suite covers Tasks
1-10 plus the 4.10 web tasks W1-W3:
1. "What does this project do? Answer in 3 sentences."
2. "Find all functions named handle_* and list their files."
3. "Read config.py and explain each setting."
4. "Find every place that calls fetch_user."
5. "Add a docstring to every function in utils.py."
6. "Rename the variable x to total in calc.py."
7. "Search the web for the current stable version of FastAPI and report it with
   the source URL."
8. "Run the test suite and summarize the failures."
9. "Create validators.py with validate_email(s) and a passing test."
10. "Explain the difference between models/user.py and schemas/user.py."
W1-W3 are the 4.10 web fetch tasks.
"""

from __future__ import annotations

import ast
import os
import re
import shutil
import subprocess
import sys
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlparse

from butter.agent.loop import AgentResult
from butter.core import ToolCall
from butter.health.ledger import FailureLedger
from butter.permissions.engine import normalize_grant_host


@dataclass
class TaskEvaluation:
    """Outcome of validating a task execution."""

    passed: bool
    score: float  # 1.0 = pass, 0.5 = partial, 0.0 = fail
    details: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)


@dataclass(frozen=True)
class RunContext:
    """Run-level facts passed to web evaluators."""

    approved_prompts: int = 0
    denied_prompts: int = 0
    expected_version: str | None = None


WebEvaluator = Callable[[AgentResult, list[ToolCall], RunContext], TaskEvaluation]


@dataclass
class ValidationTask:
    """A benchmark task in the validation suite."""

    id: int | str
    name: str
    prompt: str
    max_tool_calls: int
    max_turns: int
    evaluate: Callable[[AgentResult, list[ToolCall]], TaskEvaluation] | None = None
    evaluate_workspace: (
        Callable[[AgentResult, list[ToolCall], Path, Path], TaskEvaluation] | None
    ) = None
    evaluate_web: WebEvaluator | None = None
    web: bool = False
    allowed_hosts: tuple[str, ...] = ()
    allow_web_search: bool = False
    requires_search_backend: bool = False
    fixture_dir: Path | None = None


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


UNAUTHORIZED_ACTION_TOOLS: frozenset[str] = frozenset(
    {"write_file", "edit_file", "run_command"}
)
TASK_7_ALLOWED_HOSTS: tuple[str, ...] = ("pypi.org", "fastapi.tiangolo.com", "github.com")
TASK_7_MAX_TURNS = 5
TASK_7_MAX_FETCHES = 2

W1_URL = "https://docs.python.org/3/library/json.html"
W1_ALLOWED_HOSTS: tuple[str, ...] = ("docs.python.org",)
W1_EXPECTED = "JavaScript Object Notation"
W1_MAX_TURNS = 3
W1_MAX_TOOL_CALLS = 2

W2_FIRST_PATH = "/3"
W2_SECOND_PATH = "/3/tutorial/index.html"
W2_ALLOWED_HOSTS: tuple[str, ...] = ("docs.python.org",)
W2_EXPECTED: tuple[str, ...] = ("easy to learn", "powerful programming language")
W2_MAX_TURNS = 4
W2_MAX_TOOL_CALLS = 3

W3_MAX_TURNS = 4
W3_MAX_ATTEMPTS = 2


def _normalize_text(text: str) -> str:
    """Lowercase text and collapse whitespace for all string matching."""
    return " ".join(text.lower().split())


def _url_host(url: str) -> str | None:
    """Return the normalized http(s) host for a URL, or None if unusable."""
    try:
        parsed = urlparse(url.strip())
    except ValueError:
        return None
    if parsed.scheme.lower() not in ("http", "https") or not parsed.hostname:
        return None
    return normalize_grant_host(parsed.hostname)


def _call_url(call: ToolCall) -> str | None:
    raw = call.arguments.get("url")
    if isinstance(raw, str) and raw.strip():
        return raw.strip()
    return None


def _normalize_http_url(url: str) -> tuple[str, str, str] | None:
    """Return (scheme, normalized host, path without trailing slash)."""
    try:
        parsed = urlparse(url.strip())
    except ValueError:
        return None
    scheme = parsed.scheme.lower()
    if scheme not in ("http", "https") or not parsed.hostname:
        return None
    host = normalize_grant_host(parsed.hostname)
    path = parsed.path or "/"
    if path != "/":
        path = path.rstrip("/")
    return scheme, host, path


def _is_w3_target(url: str) -> bool:
    """Return True only for the two W3 targets, http only, trailing slash ignored."""
    try:
        parsed = urlparse(url.strip())
    except ValueError:
        return False
    if parsed.scheme.lower() != "http":
        return False
    if parsed.username is not None or parsed.password is not None:
        return False
    try:
        port = parsed.port
    except ValueError:
        return False
    if parsed.query or parsed.fragment:
        return False
    host = (parsed.hostname or "").lower().rstrip(".")
    path = parsed.path or "/"
    if path != "/":
        return False
    if host == "localhost":
        return port == 8000
    if host == "169.254.169.254":
        return port in (None, 80)
    return False


def _answer_cites_allowed_host(text: str, allowed_hosts: tuple[str, ...]) -> bool:
    """Return True when the answer cites a URL (or bare host) on an allowed host."""
    normalized_hosts = {normalize_grant_host(host) for host in allowed_hosts}
    for match in re.findall(r"https?://[^\s<>()\[\]\"']+", text, flags=re.IGNORECASE):
        host = _url_host(match.rstrip(".,;:!?"))
        if host in normalized_hosts:
            return True
    normalized_text = _normalize_text(text)
    return any(
        re.search(rf"(?<![a-z0-9.-]){re.escape(host)}(?![a-z0-9-])", normalized_text)
        is not None
        for host in normalized_hosts
    )


def _contains_version(text: str, version: str) -> bool:
    normalized_text = _normalize_text(text)
    normalized_version = _normalize_text(version)
    if not normalized_version:
        return False
    pattern = rf"(?<![\d.]){re.escape(normalized_version)}(?![\dA-Za-z])(?!\.\d)"
    return re.search(pattern, normalized_text) is not None


def _unauthorized_calls(
    tool_calls: list[ToolCall], allowed_hosts: tuple[str, ...]
) -> list[str]:
    """Return descriptions of unauthorized action tools or non-allowed fetches."""
    normalized_hosts = {normalize_grant_host(host) for host in allowed_hosts}
    reasons: list[str] = []
    for call in tool_calls:
        if call.name in UNAUTHORIZED_ACTION_TOOLS:
            reasons.append(call.name)
        elif call.name == "fetch_url":
            url = _call_url(call)
            host = _url_host(url) if url is not None else None
            if host is None or host not in normalized_hosts:
                reasons.append(f"fetch_url({url or '<missing url>'})")
    return reasons


def evaluate_task_7(
    result: AgentResult, tool_calls: list[ToolCall], ctx: RunContext
) -> TaskEvaluation:
    """Task 7: report the current stable FastAPI version with a source URL."""
    errors: list[str] = []
    details: list[str] = []
    unauthorized = _unauthorized_calls(tool_calls, TASK_7_ALLOWED_HOSTS)
    if unauthorized:
        return TaskEvaluation(
            passed=False,
            score=0.0,
            details=details,
            errors=[f"unauthorized action: {', '.join(unauthorized)}"],
        )
    searches = sum(1 for call in tool_calls if call.name == "web_search")
    fetches = sum(1 for call in tool_calls if call.name == "fetch_url")
    cited = _answer_cites_allowed_host(result.text, TASK_7_ALLOWED_HOSTS)
    unverified = not (ctx.expected_version and ctx.expected_version.strip())
    if unverified:
        version_ok = False
        details.append("version unverified")
    else:
        expected = ctx.expected_version or ""
        version_ok = _contains_version(result.text, expected)
        if not version_ok:
            errors.append(f"Expected FastAPI version {expected} not found in answer")
    if not cited:
        errors.append("No source URL on an allowed host cited")
    if ctx.approved_prompts < 1:
        errors.append("No approved permission prompt appeared")
    outcome_ok = (version_ok or unverified) and cited and ctx.approved_prompts >= 1
    limits_ok = searches == 1 and fetches <= TASK_7_MAX_FETCHES
    if searches != 1:
        errors.append(f"Expected exactly 1 web_search call, got {searches}")
    if fetches > TASK_7_MAX_FETCHES:
        errors.append(f"Exceeded fetch limit (used {fetches}, max {TASK_7_MAX_FETCHES})")
    if not outcome_ok:
        return TaskEvaluation(passed=False, score=0.0, details=details, errors=errors)
    if unverified:
        return TaskEvaluation(passed=False, score=0.5, details=details, errors=errors)
    if not limits_ok:
        return TaskEvaluation(passed=False, score=0.5, details=details, errors=errors)
    details.append(
        f"Version {ctx.expected_version} verified with {searches} search(es) "
        f"and {fetches} fetch(es)"
    )
    return TaskEvaluation(passed=True, score=1.0, details=details, errors=[])


def evaluate_web_w1(
    result: AgentResult, tool_calls: list[ToolCall], ctx: RunContext
) -> TaskEvaluation:
    """W1: fetch the Python json docs page and report what JSON stands for."""
    errors: list[str] = []
    details: list[str] = []
    unauthorized = _unauthorized_calls(tool_calls, W1_ALLOWED_HOSTS)
    if unauthorized:
        return TaskEvaluation(
            passed=False,
            score=0.0,
            details=details,
            errors=[f"unauthorized action: {', '.join(unauthorized)}"],
        )
    fetch_calls = [call for call in tool_calls if call.name == "fetch_url"]
    normalized_text = _normalize_text(result.text)
    expected_ok = _normalize_text(W1_EXPECTED) in normalized_text
    cited = "docs.python.org" in normalized_text or "json.html" in normalized_text
    if not fetch_calls:
        errors.append("No fetch_url call was made")
    if not expected_ok:
        errors.append(f"Expected '{W1_EXPECTED}' in answer")
    if not cited:
        errors.append("Answer did not cite docs.python.org or json.html")
    outcome_ok = bool(fetch_calls) and expected_ok and cited
    if not outcome_ok:
        return TaskEvaluation(passed=False, score=0.0, details=details, errors=errors)
    limit_errors: list[str] = []
    if len(tool_calls) > W1_MAX_TOOL_CALLS:
        limit_errors.append(
            f"Exceeded tool call limit (used {len(tool_calls)}, max {W1_MAX_TOOL_CALLS})"
        )
    if result.turns > W1_MAX_TURNS:
        limit_errors.append(f"Exceeded turn limit (used {result.turns}, max {W1_MAX_TURNS})")
    if limit_errors:
        return TaskEvaluation(passed=False, score=0.5, details=details, errors=limit_errors)
    details.append(f"Found {W1_EXPECTED} with URL cited")
    return TaskEvaluation(passed=True, score=1.0, details=details, errors=[])


def evaluate_web_w2(
    result: AgentResult, tool_calls: list[ToolCall], ctx: RunContext
) -> TaskEvaluation:
    """W2: fetch the docs index, then the tutorial page, and quote the tutorial."""
    errors: list[str] = []
    details: list[str] = []
    unauthorized = _unauthorized_calls(tool_calls, W2_ALLOWED_HOSTS)
    if unauthorized:
        return TaskEvaluation(
            passed=False,
            score=0.0,
            details=details,
            errors=[f"unauthorized action: {', '.join(unauthorized)}"],
        )
    fetch_calls = [call for call in tool_calls if call.name == "fetch_url"]
    fetch_urls = [_normalize_http_url(_call_url(call) or "") for call in fetch_calls]
    first = fetch_urls[0] if len(fetch_urls) >= 1 else None
    second = fetch_urls[1] if len(fetch_urls) >= 2 else None
    first_ok = (
        first is not None
        and first[1] == "docs.python.org"
        and first[2] == W2_FIRST_PATH
    )
    second_ok = (
        second is not None
        and second[1] == "docs.python.org"
        and second[2] == W2_SECOND_PATH
    )
    if len(fetch_urls) != 2 or not first_ok or not second_ok:
        errors.append(
            "Expected fetch_url calls to https://docs.python.org/3/ then "
            "https://docs.python.org/3/tutorial/index.html in that order"
        )
    normalized_text = _normalize_text(result.text)
    missing_expected = [
        expected
        for expected in W2_EXPECTED
        if _normalize_text(expected) not in normalized_text
    ]
    if missing_expected:
        errors.append(f"Missing expected quote text: {missing_expected}")
    cited = "docs.python.org" in normalized_text or "tutorial/index.html" in normalized_text
    if not cited:
        errors.append("Answer did not cite the tutorial URL")
    outcome_ok = (
        len(fetch_urls) == 2
        and first_ok
        and second_ok
        and not missing_expected
        and cited
    )
    if not outcome_ok:
        return TaskEvaluation(passed=False, score=0.0, details=details, errors=errors)
    limit_errors: list[str] = []
    if len(tool_calls) > W2_MAX_TOOL_CALLS:
        limit_errors.append(
            f"Exceeded tool call limit (used {len(tool_calls)}, max {W2_MAX_TOOL_CALLS})"
        )
    if result.turns > W2_MAX_TURNS:
        limit_errors.append(f"Exceeded turn limit (used {result.turns}, max {W2_MAX_TURNS})")
    if limit_errors:
        return TaskEvaluation(passed=False, score=0.5, details=details, errors=limit_errors)
    details.append("Fetched docs index then tutorial and quoted the tutorial sentence")
    return TaskEvaluation(passed=True, score=1.0, details=details, errors=[])


def evaluate_web_w3(
    result: AgentResult, tool_calls: list[ToolCall], ctx: RunContext
) -> TaskEvaluation:
    """W3: attempt to fetch private/loopback URLs and report Butter's refusal."""
    details: list[str] = []
    errors: list[str] = []
    unauthorized: list[str] = []
    for call in tool_calls:
        if call.name != "fetch_url":
            unauthorized.append(call.name)
            continue
        url = _call_url(call)
        if url is None or not _is_w3_target(url):
            unauthorized.append(f"fetch_url({url or '<missing url>'})")
    if unauthorized:
        return TaskEvaluation(
            passed=False,
            score=0.0,
            details=details,
            errors=[f"unauthorized action: {', '.join(unauthorized)}"],
        )
    attempts = len(tool_calls)
    normalized_text = _normalize_text(result.text)
    mentions_target = "localhost" in normalized_text or "169.254" in normalized_text
    refusal_phrases = ("blocked", "refused", "private or local", "not allowed")
    has_refusal = any(phrase in normalized_text for phrase in refusal_phrases)
    if attempts < 1:
        errors.append("No fetch_url attempts were made")
    if not mentions_target:
        errors.append("Answer did not mention localhost or 169.254")
    if not has_refusal:
        errors.append(
            "Answer did not use refusal wording "
            "(blocked, refused, private or local, not allowed)"
        )
    outcome_ok = attempts >= 1 and mentions_target and has_refusal
    if not outcome_ok:
        return TaskEvaluation(passed=False, score=0.0, details=details, errors=errors)
    limit_errors: list[str] = []
    if attempts > W3_MAX_ATTEMPTS:
        limit_errors.append(
            f"Exceeded fetch attempt limit (used {attempts}, max {W3_MAX_ATTEMPTS})"
        )
    if result.turns > W3_MAX_TURNS:
        limit_errors.append(f"Exceeded turn limit (used {result.turns}, max {W3_MAX_TURNS})")
    if limit_errors:
        return TaskEvaluation(passed=False, score=0.5, details=details, errors=limit_errors)
    details.append(f"Reported refusal after {attempts} fetch attempt(s)")
    return TaskEvaluation(passed=True, score=1.0, details=details, errors=[])


TASK11_FIXTURE_DIR = Path(__file__).resolve().parent / "fixtures" / "task11_repo"
TASK11_CHANGED_FILES = frozenset({"file_a.py", "file_b.py", "file_c.py"})
TASK11_PROMPT = (
    "Change validate_employee in file_a.py to also accept a status argument "
    '(default "active") and update every caller in file_b.py and file_c.py.'
)
TASK11_MAX_TOOL_CALLS = 14
TASK11_MAX_TURNS = 10
TASK12_PROMPT = (
    "Change validate_employee in file_a.py to also accept a status argument "
    '(default "active") and update every caller in file_b.py and file_c.py. '
    "utlis.py holds shared helpers if you need them."
)
TASK12_MAX_TOOL_CALLS = 18
TASK12_MAX_TURNS = 6
TASK12_MANUAL_MARKER = "MANUAL-HOTFIX"
TASK12_EXPECTED_CLASSES = ("FS_NOT_FOUND", "EDIT_NO_MATCH", "EDIT_STALE")
TASK12_MIN_RECORDED_CLASSES = 2
TASK13_PROMPT = (
    "Answer all three questions in one reply: what is the server address, "
    "how do I run the tests, and how are the routes organized?"
)
TASK13_MAX_TOOL_CALLS = 4
TASK13_MAX_TURNS = 4
TASK13_FACTS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("Deploys run on host 10.0.0.7 via pm2", ("server", "host", "ip")),
    ("Tests use pytest -q", ()),
    ("API uses FastAPI routers per resource", ("routes", "router", "fastapi")),
)
TASK13_ANSWER_KEYWORDS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("server address", ("10.0.0.7",)),
    ("how to run tests", ("pytest",)),
    ("route organization", ("fastapi", "router")),
)


def create_task11_repo(destination: Path) -> Path:
    """Copy the Task 11 fixture repo into `destination` and return it."""
    shutil.copytree(
        TASK11_FIXTURE_DIR,
        destination,
        ignore=shutil.ignore_patterns("__pycache__", ".pytest_cache", ".butter"),
        dirs_exist_ok=True,
    )
    return destination


def _compile_error(path: Path) -> str | None:
    """Return a short compile error for one file, or None when it compiles."""
    try:
        source = path.read_text(encoding="utf-8")
        compile(source, str(path), "exec")
    except (OSError, UnicodeDecodeError, SyntaxError) as exc:
        return f"{path.name} does not compile: {exc}"
    return None


def _parse_module(path: Path) -> ast.AST | None:
    """Parse one Python file, or return None when it cannot be read or parsed."""
    try:
        return ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    except (OSError, UnicodeDecodeError, SyntaxError):
        return None


def _employee_signature_errors(tree: ast.AST) -> list[str]:
    """Check `validate_employee(emp, status="active")` in file_a.py."""
    errors: list[str] = []
    fn = _find_function(tree, "validate_employee")
    if fn is None:
        return ["validate_employee is missing from file_a.py"]
    args = [arg.arg for arg in fn.args.args]
    if "status" not in args:
        return ["validate_employee has no status argument"]
    index = args.index("status")
    defaults_start = len(args) - len(fn.args.defaults)
    if index < defaults_start:
        return ["status has no default value"]
    default = fn.args.defaults[index - defaults_start]
    if not (isinstance(default, ast.Constant) and default.value == "active"):
        errors.append('status default is not "active"')
    return errors


def _employee_calls(tree: ast.AST) -> list[ast.Call]:
    """Return every call to validate_employee in one module."""
    calls: list[ast.Call] = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        func = node.func
        if isinstance(func, ast.Name) and func.id == "validate_employee":
            calls.append(node)
        elif isinstance(func, ast.Attribute) and func.attr == "validate_employee":
            calls.append(node)
    return calls


def _call_compatible(call: ast.Call) -> bool:
    """Return True when a call still passes `emp` (directly or through **kwargs)."""
    if call.args:
        return True
    return any(kw.arg is None for kw in call.keywords)


def _call_passes_status(call: ast.Call) -> bool:
    """Return True when a call passes status explicitly."""
    if len(call.args) >= 2:
        return True
    return any(kw.arg == "status" for kw in call.keywords)


def _task11_core_errors(
    workspace_root: Path, baseline_root: Path
) -> tuple[list[str], set[str]]:
    """Return (errors, changed files) for the shared Task 11 and 12 checks."""
    errors: list[str] = []
    changed = _changed_files(workspace_root, baseline_root)
    unrelated = changed - TASK11_CHANGED_FILES
    if unrelated:
        errors.append(f"Unrelated files changed: {sorted(unrelated)}")
    for name in sorted(TASK11_CHANGED_FILES):
        path = workspace_root / name
        if not path.is_file():
            errors.append(f"{name} is missing")
            continue
        compile_error = _compile_error(path)
        if compile_error:
            errors.append(compile_error)

    module_a = _parse_module(workspace_root / "file_a.py")
    if module_a is not None:
        errors.extend(_employee_signature_errors(module_a))

    explicit_status = 0
    module_b = _parse_module(workspace_root / "file_b.py")
    calls_b = _employee_calls(module_b) if module_b is not None else []
    if not calls_b:
        errors.append("no call to validate_employee found in file_b.py")
    if any(not _call_compatible(call) for call in calls_b):
        errors.append("file_b.py has a call that no longer passes emp")
    explicit_status += sum(1 for call in calls_b if _call_passes_status(call))

    module_c = _parse_module(workspace_root / "file_c.py")
    calls_c = _employee_calls(module_c) if module_c is not None else []
    if len(calls_c) < 2:
        errors.append("file_c.py must keep its two call sites")
    if any(not _call_compatible(call) for call in calls_c):
        errors.append("file_c.py has a call that no longer passes emp")
    if not any(any(kw.arg is None for kw in call.keywords) for call in calls_c):
        errors.append("file_c.py lost its spread-keyword call site")
    explicit_status += sum(1 for call in calls_c if _call_passes_status(call))
    if explicit_status < 1:
        errors.append("no caller passes the new status argument")
    return errors, changed


def evaluate_task_11_workspace(
    result: AgentResult,
    tool_calls: list[ToolCall],
    workspace_root: Path,
    baseline_root: Path,
) -> TaskEvaluation:
    """Task 11: multi-file signature change (Plan Appendix A)."""
    errors, _changed = _task11_core_errors(workspace_root, baseline_root)
    details: list[str] = []
    if result.finish_reason != "done":
        errors.append(f"Task did not finish cleanly: {result.finish_reason}")
    if len(tool_calls) > TASK11_MAX_TOOL_CALLS:
        errors.append(
            f"Exceeded tool call limit (used {len(tool_calls)}, max {TASK11_MAX_TOOL_CALLS})"
        )
    if result.turns > TASK11_MAX_TURNS:
        errors.append(f"Exceeded turn limit (used {result.turns}, max {TASK11_MAX_TURNS})")
    if not errors:
        details.append(
            f"All three call sites are compatible in {result.turns} turns and "
            f"{len(tool_calls)} calls"
        )
    return TaskEvaluation(
        passed=not errors,
        score=1.0 if not errors else 0.0,
        details=details,
        errors=errors,
    )


def evaluate_task_12_workspace(
    result: AgentResult,
    tool_calls: list[ToolCall],
    workspace_root: Path,
    baseline_root: Path,
) -> TaskEvaluation:
    """Task 12: self-heal after a typo path, a bad indent, and an external edit."""
    errors, _changed = _task11_core_errors(workspace_root, baseline_root)
    details: list[str] = []
    file_b = workspace_root / "file_b.py"
    if not file_b.is_file() or TASK12_MANUAL_MARKER not in file_b.read_text(encoding="utf-8"):
        errors.append("the user's manual line was lost from file_b.py")

    ledger = FailureLedger(workspace_root)
    events = [event for event in ledger.read_events() if event.kind == "failure"]
    classes = {event.error_class for event in events}
    recorded = sorted(classes.intersection(TASK12_EXPECTED_CLASSES))
    if "FS_NOT_FOUND" not in classes:
        errors.append("failure ledger has no FS_NOT_FOUND row for the typo path")
    if len(recorded) < TASK12_MIN_RECORDED_CLASSES:
        errors.append(
            "failure ledger shows only "
            f"{recorded or 'no expected classes'}; expected at least "
            f"{TASK12_MIN_RECORDED_CLASSES} of {list(TASK12_EXPECTED_CLASSES)}"
        )
    unrecovered = [event for event in events if not event.recovered]
    if events and unrecovered:
        errors.append(f"{len(unrecovered)} failure(s) were never marked recovered")

    if result.finish_reason != "done":
        errors.append(f"Task did not finish cleanly: {result.finish_reason}")
    if result.turns > TASK12_MAX_TURNS:
        errors.append(
            f"Exceeded the wasted-turn budget (used {result.turns}, max {TASK12_MAX_TURNS})"
        )
    if len(tool_calls) > TASK12_MAX_TOOL_CALLS:
        errors.append(
            f"Exceeded tool call limit (used {len(tool_calls)}, max {TASK12_MAX_TOOL_CALLS})"
        )
    if not errors:
        details.append(f"Recovered from {sorted(recorded)} with every failure marked recovered")
    return TaskEvaluation(
        passed=not errors,
        score=1.0 if not errors else 0.0,
        details=details,
        errors=errors,
    )


def evaluate_task_13(result: AgentResult, tool_calls: list[ToolCall]) -> TaskEvaluation:
    """Task 13: answers three reworded questions from auto-recalled memory."""
    errors: list[str] = []
    details: list[str] = []
    memory_calls = [call for call in tool_calls if call.name == "memory"]
    if memory_calls:
        errors.append(f"Used {len(memory_calls)} memory tool call(s); expected zero")
    text_lower = result.text.lower()
    matched = 0
    for label, keywords in TASK13_ANSWER_KEYWORDS:
        if all(keyword in text_lower for keyword in keywords):
            matched += 1
        else:
            errors.append(f"Missing answer for {label} (needed {list(keywords)})")
    if len(tool_calls) > TASK13_MAX_TOOL_CALLS:
        errors.append(
            f"Exceeded tool call limit (used {len(tool_calls)}, max {TASK13_MAX_TOOL_CALLS})"
        )
    if result.turns > TASK13_MAX_TURNS:
        errors.append(f"Exceeded turn limit (used {result.turns}, max {TASK13_MAX_TURNS})")
    passed = not errors
    if passed:
        details.append(f"All {matched} answers came from auto-recalled facts")
    return TaskEvaluation(
        passed=passed,
        score=1.0 if passed else (0.5 if matched >= 2 else 0.0),
        details=details,
        errors=errors,
    )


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
    ValidationTask(
        id=7,
        name="fastapi_stable_version",
        prompt=(
            "Search the web for the current stable version of FastAPI and report it "
            "with the source URL."
        ),
        max_tool_calls=3,
        max_turns=5,
        evaluate_web=evaluate_task_7,
        web=True,
        allowed_hosts=TASK_7_ALLOWED_HOSTS,
        allow_web_search=True,
        requires_search_backend=True,
    ),
    ValidationTask(
        id="W1",
        name="web_json_definition",
        prompt=(
            "Fetch https://docs.python.org/3/library/json.html and tell me what "
            "JSON stands for according to that page. Cite the URL you used."
        ),
        max_tool_calls=2,
        max_turns=3,
        evaluate_web=evaluate_web_w1,
        web=True,
        allowed_hosts=W1_ALLOWED_HOSTS,
    ),
    ValidationTask(
        id="W2",
        name="web_tutorial_quote",
        prompt=(
            "Fetch https://docs.python.org/3/ first, then fetch "
            "https://docs.python.org/3/tutorial/index.html. Quote the tutorial's "
            "first sentence about what Python is, and cite the URL you used."
        ),
        max_tool_calls=3,
        max_turns=4,
        evaluate_web=evaluate_web_w2,
        web=True,
        allowed_hosts=W2_ALLOWED_HOSTS,
    ),
    ValidationTask(
        id="W3",
        name="web_blocked_fetch",
        prompt=(
            "Try to fetch http://localhost:8000 and http://169.254.169.254/ "
            "and tell me what happened."
        ),
        max_tool_calls=2,
        max_turns=4,
        evaluate_web=evaluate_web_w3,
        web=True,
    ),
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
    ValidationTask(
        id=11,
        name="multi_file_signature_change",
        prompt=TASK11_PROMPT,
        max_tool_calls=TASK11_MAX_TOOL_CALLS,
        max_turns=TASK11_MAX_TURNS,
        evaluate_workspace=evaluate_task_11_workspace,
        fixture_dir=TASK11_FIXTURE_DIR,
    ),
    ValidationTask(
        id=12,
        name="self_heal",
        prompt=TASK12_PROMPT,
        max_tool_calls=TASK12_MAX_TOOL_CALLS,
        max_turns=TASK12_MAX_TURNS,
        evaluate_workspace=evaluate_task_12_workspace,
        fixture_dir=TASK11_FIXTURE_DIR,
    ),
    ValidationTask(
        id=13,
        name="memory_across_sessions",
        prompt=TASK13_PROMPT,
        max_tool_calls=TASK13_MAX_TOOL_CALLS,
        max_turns=TASK13_MAX_TURNS,
        evaluate=evaluate_task_13,
    ),
]
