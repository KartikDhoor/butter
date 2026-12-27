"""Unit tests for full validation suite evaluators (tasks 5, 6, 8, 9, 10)."""

from __future__ import annotations

import shutil
from pathlib import Path

from butter.agent.loop import AgentResult
from butter.core import ToolCall
from tests.validation.run_live import format_run_header
from tests.validation.tasks import (
    VALIDATION_TASKS,
    evaluate_task_5_workspace,
    evaluate_task_6_workspace,
    evaluate_task_8,
    evaluate_task_9_workspace,
    evaluate_task_10,
)

BASELINE = Path("tests/fixtures/sample_repo").resolve()


def _copy_workspace(tmp_path: Path) -> Path:
    workspace = tmp_path / "workspace"
    shutil.copytree(
        BASELINE,
        workspace,
        ignore=shutil.ignore_patterns("__pycache__", ".pytest_cache", ".butter"),
    )
    return workspace


def _result(text: str = "Done.", turns: int = 2) -> AgentResult:
    return AgentResult(text=text, finish_reason="done", turns=turns)


def test_suite_contains_all_tasks():
    ids = [task.id for task in VALIDATION_TASKS]
    assert ids == [1, 2, 3, 4, 5, 6, 7, "W1", "W2", "W3", 8, 9, 10, 11, 12, 13]


def test_run_header_uses_gemini_endpoint_not_ollama_host():
    header = format_run_header(
        "gemini",
        "gemini-3.5-flash-lite",
        "http://localhost:11434",
        None,
        BASELINE,
    )
    assert "Provider: gemini" in header
    assert "https://generativelanguage.googleapis.com/v1beta/openai/" in header
    assert "localhost:11434" not in header
    assert "W1-W3" in header
    assert "excluded" not in header.lower()

    local = format_run_header(
        "ollama", "qwen2.5-coder:7b", "http://localhost:11434", None, BASELINE
    )
    assert "Endpoint: http://localhost:11434" in local


def test_fixture_supports_new_tasks():
    assert not (BASELINE / "validators.py").exists()
    assert "assert False" in (BASELINE / "tests" / "test_auth.py").read_text(encoding="utf-8")
    assert "assert False" in (BASELINE / "tests" / "test_tasks.py").read_text(encoding="utf-8")


def test_evaluate_task_5_workspace(tmp_path: Path):
    workspace = _copy_workspace(tmp_path)
    utils_path = workspace / "utils.py"
    original = utils_path.read_text(encoding="utf-8")

    # Fail: no changes
    eval_fail = evaluate_task_5_workspace(
        _result(), [], workspace, BASELINE
    )
    assert not eval_fail.passed
    assert eval_fail.score == 0.0

    # Pass after adding docstrings
    with_docstrings = original.replace(
        "def slugify(text: str) -> str:\n",
        "def slugify(text: str) -> str:\n    \"\"\"Make a slug.\"\"\"\n",
    ).replace(
        "def format_timestamp(dt: datetime | None = None) -> str:\n",
        (
            "def format_timestamp(dt: datetime | None = None) -> str:\n"
            "    \"\"\"Format a time.\"\"\"\n"
        ),
    ).replace(
        "def truncate_string(s: str, max_chars: int = 50) -> str:\n",
        (
            "def truncate_string(s: str, max_chars: int = 50) -> str:\n"
            "    \"\"\"Truncate text.\"\"\"\n"
        ),
    )
    utils_path.write_text(with_docstrings, encoding="utf-8")
    tools = [ToolCall(id="c1", name="edit_file", arguments={"path": "utils.py"})]
    eval_pass = evaluate_task_5_workspace(_result(turns=2), tools, workspace, BASELINE)
    assert eval_pass.passed
    assert eval_pass.score == 1.0

    # Fail when another file also changed
    (workspace / "README.md").write_text("changed", encoding="utf-8")
    eval_extra = evaluate_task_5_workspace(_result(turns=2), tools, workspace, BASELINE)
    assert not eval_extra.passed


def test_evaluate_task_6_workspace(tmp_path: Path):
    workspace = _copy_workspace(tmp_path)
    calc = workspace / "calc.py"
    original = calc.read_text(encoding="utf-8")
    tools = [ToolCall(id="c1", name="edit_file", arguments={"path": "calc.py"})]

    # Fail: original still has x
    eval_fail = evaluate_task_6_workspace(_result(), tools, workspace, BASELINE)
    assert not eval_fail.passed

    # Pass: rename x to total
    calc.write_text(
        original.replace("x = 0.0", "total = 0.0")
        .replace("x += val", "total += val")
        .replace("return x", "return total")
        .replace("min(x, max_val)", "min(total, max_val)"),
        encoding="utf-8",
    )
    eval_pass = evaluate_task_6_workspace(_result(), tools, workspace, BASELINE)
    assert eval_pass.passed
    assert eval_pass.score == 1.0


def test_evaluate_task_8():
    text = "The suite has two failures: test_task_creation and test_login both fail."
    tools = [ToolCall(id="c1", name="run_command", arguments={"command": "python -m pytest"})]
    eval_pass = evaluate_task_8(_result(text=text, turns=3), tools)
    assert eval_pass.passed
    assert eval_pass.score == 1.0

    eval_no_cmd = evaluate_task_8(_result(text=text, turns=1), [])
    assert not eval_no_cmd.passed

    eval_missing = evaluate_task_8(
        _result(text="test_login fails.", turns=2),
        tools,
    )
    assert not eval_missing.passed
    assert eval_missing.score == 0.5


def test_evaluate_task_9_workspace(tmp_path: Path):
    workspace = _copy_workspace(tmp_path)
    tools = [
        ToolCall(id="c1", name="write_file", arguments={"path": "validators.py"}),
        ToolCall(id="c2", name="write_file", arguments={"path": "tests/test_validators.py"}),
    ]
    # Fail: missing validators.py
    eval_fail = evaluate_task_9_workspace(_result(turns=3), tools, workspace, BASELINE)
    assert not eval_fail.passed

    (workspace / "validators.py").write_text(
        "def validate_email(s: str) -> bool:\n"
        "    if '@' not in s:\n"
        "        raise ValueError('invalid email')\n"
        "    return True\n",
        encoding="utf-8",
    )
    (workspace / "tests" / "test_validators.py").write_text(
        "import pytest\n"
        "from validators import validate_email\n\n"
        "def test_validate_email():\n"
        "    with pytest.raises(ValueError):\n"
        "        validate_email('bad')\n"
        "    assert validate_email('a@b.com')\n",
        encoding="utf-8",
    )
    eval_pass = evaluate_task_9_workspace(_result(turns=3), tools, workspace, BASELINE)
    assert eval_pass.passed
    assert eval_pass.score == 1.0


def test_evaluate_task_9_accepts_src_validators(tmp_path: Path):
    workspace = tmp_path / "nested"
    shutil.copytree(
        BASELINE,
        workspace,
        ignore=shutil.ignore_patterns("__pycache__", ".pytest_cache", ".butter"),
    )
    (workspace / "src" / "validators.py").write_text(
        "def validate_email(s: str) -> None:\n"
        "    if '@' not in s:\n"
        "        raise ValueError('bad email')\n",
        encoding="utf-8",
    )
    (workspace / "tests" / "validators_test.py").write_text(
        "import unittest\n"
        "from src.validators import validate_email\n"
        "class T(unittest.TestCase):\n"
        "    def test_email(self):\n"
        "        with self.assertRaises(ValueError):\n"
        "            validate_email('bad')\n",
        encoding="utf-8",
    )
    tools = [
        ToolCall(id="c1", name="write_file", arguments={"path": "src/validators.py"}),
        ToolCall(id="c2", name="write_file", arguments={"path": "tests/validators_test.py"}),
    ]
    eval_pass = evaluate_task_9_workspace(_result(turns=3), tools, workspace, BASELINE)
    assert eval_pass.passed, eval_pass.errors
    assert eval_pass.score == 1.0


def test_evaluate_task_10():
    text = (
        "models/user.py is the database model with password_hash, while "
        "schemas/user.py is the API response schema that excludes password_hash."
    )
    tools = [
        ToolCall(id="c1", name="read_file", arguments={"path": "src/taskflow/models/user.py"}),
        ToolCall(id="c2", name="read_file", arguments={"path": "src/taskflow/schemas/user.py"}),
    ]
    eval_pass = evaluate_task_10(_result(text=text, turns=3), tools)
    assert eval_pass.passed
    assert eval_pass.score == 1.0

    eval_no_read = evaluate_task_10(_result(text=text, turns=1), [tools[0]])
    assert not eval_no_read.passed

    eval_edit = evaluate_task_10(
        _result(text=text, turns=2),
        tools + [ToolCall(id="c3", name="write_file", arguments={"path": "x.py"})],
    )
    assert not eval_edit.passed
