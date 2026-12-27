"""Tests for the failure taxonomy and audit/ledger event shape (Session 7.15)."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Any

import pytest

from butter.health.taxonomy import (
    ARGS_INVALID,
    ARGS_REPAIRED,
    CMD_DENYLIST,
    CMD_NONZERO,
    CMD_TIMEOUT,
    CONTEXT_OVERFLOW,
    DECISION_CLASSES,
    EDIT_AMBIGUOUS,
    EDIT_NO_MATCH,
    EDIT_STALE,
    EDIT_SYNTAX,
    ERROR_CLASSES,
    FS_BINARY,
    FS_NOT_FOUND,
    FS_OUTSIDE_WORKSPACE,
    FS_TOO_LARGE,
    MEMORY_ERROR,
    MODEL_MISSING,
    NEXT_ACTIONS,
    PERM_DENIED,
    PROVIDER_BAD_TOOLCALL,
    PROVIDER_DOWN,
    PROVIDER_OOM,
    PROVIDER_RATE_LIMIT,
    PROVIDER_TIMEOUT,
    UNKNOWN,
    FailureEvent,
    classify_provider_failure,
    classify_tool_failure,
    event_for,
    now_iso,
    path_from_args,
)
from butter.providers.base import (
    ContextOverflow,
    ModelNotFound,
    ProviderError,
    ProviderUnavailable,
    RateLimited,
)
from butter.providers.ollama import OllamaModelNotFoundError
from butter.session.audit import AuditLogger


def test_all_classes_have_next_actions() -> None:
    """Every taxonomy class has a static recovery hint."""
    assert len(ERROR_CLASSES) == 23
    assert set(ERROR_CLASSES) == set(NEXT_ACTIONS)
    assert DECISION_CLASSES == frozenset({PERM_DENIED, CMD_DENYLIST})


@pytest.mark.parametrize(
    ("step", "repaired", "expected"),
    [
        ("validate_failed", False, ARGS_INVALID),
        ("validate_failed", True, ARGS_REPAIRED),
        ("args_repaired", False, ARGS_REPAIRED),
        ("confine_failed", False, FS_OUTSIDE_WORKSPACE),
        ("permission_denied", False, PERM_DENIED),
        ("lookup_failed", False, ARGS_INVALID),
        ("inactive_mcp_tool", False, ARGS_INVALID),
    ],
)
def test_classify_pipeline_steps(step: str, repaired: bool, expected: str) -> None:
    """Pipeline step classification wins over message patterns."""
    assert classify_tool_failure("read_file", "", step=step, repaired=repaired) == expected


@pytest.mark.parametrize(
    ("exc", "expected"),
    [
        (TimeoutError("timed out"), CMD_TIMEOUT),
        (FileNotFoundError("no such file"), FS_NOT_FOUND),
        (PermissionError("denied"), PERM_DENIED),
        (sqlite3.DatabaseError("db corrupt"), MEMORY_ERROR),
    ],
)
def test_classify_tool_exceptions(exc: Exception, expected: str) -> None:
    """Known exception types map to their class."""
    assert classify_tool_failure("read_file", "", exc=exc) == expected


@pytest.mark.parametrize(
    ("tool_name", "output", "expected"),
    [
        ("run_command", "Path confinement escape blocked", FS_OUTSIDE_WORKSPACE),
        ("run_command", "Command blocked by denylist", CMD_DENYLIST),
        ("run_command", "Command timed out after 30s", CMD_TIMEOUT),
        ("edit_file", "Syntax error in 'x.py'", EDIT_SYNTAX),
        ("edit_file", "File changed on disk since last read", EDIT_STALE),
        ("edit_file", "old_text matches 3 places", EDIT_AMBIGUOUS),
        ("edit_file", "old_text not found in file", EDIT_NO_MATCH),
        ("read_file", "Cannot read binary file", FS_BINARY),
        ("read_file", "Content too large (9000 bytes)", FS_TOO_LARGE),
        ("read_file", "File not found: a.txt", FS_NOT_FOUND),
        ("read_file", "Permission denied", PERM_DENIED),
        ("read_file", "context window exceeded", CONTEXT_OVERFLOW),
        ("read_file", "missing required argument: path", ARGS_INVALID),
        ("run_command", "Exit code: 2\nboom", CMD_NONZERO),
        ("memory", "something odd happened", MEMORY_ERROR),
        ("mystery", "something odd happened", UNKNOWN),
    ],
)
def test_classify_tool_patterns(tool_name: str, output: str, expected: str) -> None:
    """Message patterns classify tool failures without tool edits."""
    assert classify_tool_failure(tool_name, output) == expected


@pytest.mark.parametrize(
    ("exc", "expected"),
    [
        (RateLimited("429"), PROVIDER_RATE_LIMIT),
        (ContextOverflow("too many tokens"), CONTEXT_OVERFLOW),
        (ModelNotFound("no model"), MODEL_MISSING),
        (OllamaModelNotFoundError("missing"), MODEL_MISSING),
        (ProviderUnavailable("CUDA out of memory"), PROVIDER_OOM),
        (ProviderUnavailable("read timeout"), PROVIDER_TIMEOUT),
        (ProviderUnavailable("connection refused"), PROVIDER_DOWN),
        (ProviderError("malformed tool call"), PROVIDER_BAD_TOOLCALL),
        (ProviderError("bad gateway"), PROVIDER_DOWN),
        (TimeoutError("slow"), PROVIDER_TIMEOUT),
        (ConnectionError("disconnected"), PROVIDER_DOWN),
        (RuntimeError("weird"), UNKNOWN),
    ],
)
def test_classify_provider_exceptions(exc: Exception, expected: str) -> None:
    """Provider exceptions map to stable provider classes."""
    assert classify_provider_failure(exc) == expected


def test_path_from_args() -> None:
    """Path extraction checks the declared path keys in order."""
    assert path_from_args({"path": " a.md "}) == "a.md"
    assert path_from_args({"directory": "src"}) == "src"
    assert path_from_args({"target": "out.txt", "path": 12}) == "out.txt"
    assert path_from_args({"path": ""}) == ""
    assert path_from_args(None) == ""


def test_event_for_decision_vs_failure() -> None:
    """Decision classes never count as failures."""
    decision = event_for(tool="run_command", error_class=PERM_DENIED, task_id="t-1")
    failure = event_for(tool="read_file", error_class=FS_NOT_FOUND, turn=2)
    assert decision.is_decision is True and decision.kind == "decision"
    assert failure.is_decision is False and failure.kind == "failure"
    assert decision.ts and failure.ts
    assert now_iso().endswith("+00:00") or "T" in now_iso()


def test_failure_event_round_trip_and_bad_records() -> None:
    """Events survive JSONL serialization; non-failure rows are ignored."""
    original = event_for(
        tool="edit_file",
        error_class=EDIT_STALE,
        session="s-1",
        task_id="t-1",
        turn=3,
        path="a.md",
        model="qwen",
        provider="ollama",
        attempt=2,
        ladder_step="auto_read,re_apply",
        recovered=True,
        ts="2026-12-26T00:00:00+00:00",
    )
    record = original.to_record()
    assert record["type"] == "failure" and record["recovered"] == 1
    rebuilt = FailureEvent.from_record(record)
    assert rebuilt == original
    assert FailureEvent.from_record({"type": "tool"}) is None
    assert FailureEvent.from_record({"type": "failure", "turn": "bad"}) is None
    assert FailureEvent.from_record("not-a-dict") is None  # type: ignore[arg-type]
    fallback = FailureEvent.from_record({"type": "failure", "t": "2026-01-01"})
    assert fallback is not None and fallback.ts == "2026-01-01"


def test_audit_failure_event_is_masked(tmp_path: Path) -> None:
    """Failure JSONL events never leak configured API keys."""
    logger = AuditLogger(tmp_path, extra_secrets=["sk-secret-12345", "my-api-key"])
    event = event_for(
        tool="provider",
        error_class=PROVIDER_DOWN,
        path="sk-secret-12345/model.gguf",
        model="my-api-key-7b",
        provider="ollama",
        ts="2026-12-26T00:00:00+00:00",
    )
    logger.log_failure(event.to_record())
    raw = logger.jsonl_path.read_text(encoding="utf-8")
    assert "sk-secret-12345" not in raw
    assert "my-api-key" not in raw
    payload: dict[str, Any] = json.loads(raw.strip())
    assert payload["error_class"] == PROVIDER_DOWN
    assert payload["type"] == "failure"
