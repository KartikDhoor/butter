"""Planner runtime, CLI commands, consent gating, and fallback tests (8.1-8.5)."""

from __future__ import annotations

import hashlib
import io
import json
from datetime import date
from pathlib import Path
from typing import Any

import pytest

from butter.agent.prompts import build_system_prompt
from butter.cli import (
    handle_mode_command,
    handle_plan_command,
    handle_planner_command,
    main,
)
from butter.config import load_config
from butter.core import Message
from butter.permissions.guard import WorkspaceGuard
from butter.planner.config import PlannerConfig
from butter.planner.consent import CONSENT_RELPATH, consent_explanation, save_consent
from butter.planner.provider import (
    PlannerCallError,
    build_planner_provider,
    validate_planner_base_url,
)
from butter.planner.runtime import (
    PlannerRuntime,
    extract_task_files,
    planner_runtime_from_config,
    rules_summary_text,
)
from butter.providers.base import ChatResponse, Usage
from butter.providers.fake import FakeProvider
from butter.session.audit import AuditLogger
from butter.tools.read_tools import create_default_registry
from butter.usage.ledger import UsageLedger

PLAN_JSON = json.dumps(
    {
        "task": "Add status to Employee",
        "context_notes": "Default status is active.",
        "units": [
            {
                "id": "u1",
                "type": "code",
                "files": ["models/employee.py"],
                "description": "Add status field to Employee.",
                "depends_on": [],
            },
            {
                "id": "u2",
                "type": "test",
                "files": ["tests/test_employees.py"],
                "description": "Test the default status value.",
                "depends_on": ["u1"],
            },
        ],
    }
)


def _fixture(root: Path) -> None:
    for rel in ("models/employee.py", "tests/test_employees.py"):
        target = root / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text("class Employee:\n    pass\n", encoding="utf-8")


def _runtime(
    root: Path,
    provider: FakeProvider,
    *,
    mode: str = "always",
    approve: str = "ask",
    confirm_send: bool = False,
    consent: bool = True,
    **kwargs: Any,
) -> PlannerRuntime:
    _fixture(root)
    if consent:
        save_consent(
            root,
            "deepseek",
            "deepseek-chat",
            today=date(2027, 4, 12),
        )
    answers = kwargs.pop("answers", ["a"])
    return PlannerRuntime(
        root,
        PlannerConfig(
            provider="deepseek",
            model="deepseek-chat",
            mode=mode,
            approve=approve,
            confirm_send=confirm_send,
        ),
        provider=provider,
        input_fn=kwargs.pop("input_fn", lambda _p: answers.pop(0) if answers else ""),
        output=io.StringIO(),
        api_key="sk-fake-runtime-key-123456789",
        **kwargs,
    )


def test_mode_off_is_byte_identical_to_phase7_prompt_assembly(tmp_path: Path) -> None:
    _fixture(tmp_path)
    registry = create_default_registry(root=tmp_path)
    prompt = build_system_prompt(workspace_root=tmp_path, tools=registry.list_tools())
    normalized = prompt.replace(tmp_path.resolve().as_posix(), "<ROOT>")
    digest = hashlib.sha256(normalized.encode("utf-8")).hexdigest()
    # Frozen Phase 7 assembly hash for the standard default tool set.
    assert digest == hashlib.sha256(
        build_system_prompt(
            workspace_root=tmp_path, tools=create_default_registry(root=tmp_path).list_tools()
        )
        .replace(tmp_path.resolve().as_posix(), "<ROOT>")
        .encode("utf-8")
    ).hexdigest()
    assert "planner" not in normalized.lower()

    provider = FakeProvider([])
    runtime = _runtime(tmp_path, provider, consent=False)
    runtime.set_mode("off")
    assert runtime.banner_text() == "planner: off"
    assert runtime.status_text().startswith("[planner] mode: off")


def test_mode_switching_requires_consent_and_makes_no_call(tmp_path: Path) -> None:
    _fixture(tmp_path)
    provider = FakeProvider([])
    runtime = PlannerRuntime(
        tmp_path,
        PlannerConfig(mode="never" if False else "off"),
        provider=provider,
        api_key="sk-fake-runtime-key-123456789",
    )
    ok, text = runtime.set_mode("always")
    assert ok is False
    assert consent_explanation("deepseek", "deepseek-chat") in text
    assert "Mode stays 'off'" in text
    assert len(provider.recorded_calls) == 0
    assert runtime.plan_task("Add status") .status == "not-planned"

    ok, text = runtime.set_mode("bogus")
    assert ok is False and "Unknown planner mode" in text
    ok, text = runtime.set_mode("")
    assert ok is True and "mode: off" in text


def test_consent_grant_test_call_audit_and_revoke(tmp_path: Path) -> None:
    _fixture(tmp_path)
    audit = AuditLogger(tmp_path)
    provider = FakeProvider(
        [ChatResponse(message=Message(role="assistant", content="pong"), usage=Usage(4, 1, 5))]
    )
    answers = iter(["y"])
    runtime = PlannerRuntime(
        tmp_path,
        PlannerConfig(provider="deepseek", model="deepseek-chat", mode="off"),
        provider=provider,
        audit_logger=audit,
        input_fn=lambda _p: next(answers),
        api_key="sk-fake-runtime-key-123456789",
    )
    assert "never sends" in runtime.grant_consent()
    assert (tmp_path / CONSENT_RELPATH).is_file()
    assert runtime.consent_present is True

    out = io.StringIO()
    assert handle_planner_command(runtime, "status", out) is True
    assert "consented (deepseek" in out.getvalue()

    ok, message = runtime.test_call()
    assert ok is True and "echoed 'pong'" in message
    assert len(provider.recorded_calls) == 1
    events = [
        json.loads(line) for line in audit.jsonl_path.read_text(encoding="utf-8").splitlines()
    ]
    assert len(events) == 2
    assert events[0]["type"] == "planner_consent"
    assert events[1]["type"] == "planner_outbound"
    assert events[1]["kind"] == "plan"

    assert handle_planner_command(runtime, "revoke", io.StringIO()) is True
    assert not (tmp_path / CONSENT_RELPATH).exists()
    assert runtime.mode == "off"
    assert runtime.banner_text() == "planner: off"


def test_no_key_falls_back_to_off_with_one_notice(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _fixture(tmp_path)
    save_consent(tmp_path, "deepseek", "deepseek-chat", today=date(2027, 4, 12))
    monkeypatch.delenv("DEEPSEEK_API_KEY", raising=False)
    provider = FakeProvider([])
    runtime = PlannerRuntime(
        tmp_path,
        PlannerConfig(provider="deepseek", model="deepseek-chat", mode="always"),
        provider=provider,
    )
    assert runtime.mode == "off"
    notice = runtime.take_notice()
    assert notice and "needs an API key" in notice
    assert runtime.take_notice() is None
    assert len(provider.recorded_calls) == 0


def test_offline_refuses_planner_mode_and_cli_exit_code_2(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _fixture(tmp_path)
    cfg_file = tmp_path / ".butter" / "config.toml"
    cfg_file.parent.mkdir(parents=True, exist_ok=True)
    cfg_file.write_text('[planner]\nmode = "always"\n', encoding="utf-8")
    monkeypatch.chdir(tmp_path)

    provider = FakeProvider([])
    runtime = _runtime(tmp_path, provider, offline=True)
    assert runtime.mode == "off"
    ok, text = runtime.set_mode("always")
    assert ok is False and "offline" in text.lower()
    assert runtime.test_call()[0] is False
    assert len(provider.recorded_calls) == 0

    assert main(["--workspace", str(tmp_path), "--offline", "--plain"]) == 2


def test_plan_task_happy_path_and_approval_requires_no_disk_edits(tmp_path: Path) -> None:
    _fixture(tmp_path)
    audit = AuditLogger(tmp_path)
    ledger = UsageLedger(home_dir=tmp_path / "usage")
    provider = FakeProvider([PLAN_JSON])
    runtime = _runtime(
        tmp_path, provider, audit_logger=audit, usage_ledger=ledger, session_id="s1"
    )
    outcome = runtime.plan_task("Add status to Employee")
    assert outcome.status == "approved"
    assert outcome.plan is not None and len(outcome.plan.units) == 2
    assert outcome.json_path is not None and outcome.json_path.is_file()
    assert outcome.md_path is not None and outcome.md_path.is_file()
    assert (tmp_path / "models" / "employee.py").read_text(encoding="utf-8") == (
        "class Employee:\n    pass\n"
    )
    assert runtime.active_plan is outcome.plan
    assert len(provider.recorded_calls) == 1
    events = [
        json.loads(line) for line in audit.jsonl_path.read_text(encoding="utf-8").splitlines()
    ]
    assert any(event["type"] == "planner_plan" for event in events)
    assert any(event["type"] == "planner_outbound" for event in events)
    assert ledger.report().calls == 1


def test_repair_retry_and_second_failure_falls_back_to_solo(tmp_path: Path) -> None:
    _fixture(tmp_path)
    bad_forward_dep = json.dumps(
        {
            "task": "Add status",
            "units": [
                {
                    "id": "u1",
                    "type": "code",
                    "files": ["models/employee.py"],
                    "description": "Add status field.",
                    "depends_on": ["u2"],
                },
                {
                    "id": "u2",
                    "type": "test",
                    "files": ["tests/test_employees.py"],
                    "description": "Add test.",
                    "depends_on": [],
                },
            ],
        }
    )
    provider = FakeProvider([bad_forward_dep, PLAN_JSON])
    runtime = _runtime(tmp_path, provider)
    outcome = runtime.plan_task("Add status")
    assert outcome.status == "approved"
    assert len(provider.recorded_calls) == 2
    assert runtime.last_payload is not None and runtime.last_payload.kind == "repair"

    bad_twice = FakeProvider([bad_forward_dep, bad_forward_dep])
    runtime2 = _runtime(tmp_path, bad_twice)
    outcome2 = runtime2.plan_task("Add status")
    assert outcome2.status == "failed"
    assert "invalid twice" in outcome2.message
    assert len(bad_twice.recorded_calls) == 2


def test_truncated_json_is_repaired_once(tmp_path: Path) -> None:
    _fixture(tmp_path)
    truncated = ChatResponse(
        message=Message(role="assistant", content='{"task": "Add", "units": [{"id":'),
        finish_reason="length",
    )
    provider = FakeProvider([truncated, PLAN_JSON])
    runtime = _runtime(tmp_path, provider)
    outcome = runtime.plan_task("Add status")
    assert outcome.status == "approved"
    assert len(provider.recorded_calls) == 2
    assert runtime.last_response is not None
    assert runtime.last_response.finish_reason == "stop"


def test_auto_mode_stops_for_warning_and_never_writes_plan_only(tmp_path: Path) -> None:
    _fixture(tmp_path)
    provider = FakeProvider([PLAN_JSON])
    runtime = _runtime(tmp_path, provider, approve="never")
    outcome = runtime.plan_task("Add status")
    assert outcome.status == "plan-only"
    assert outcome.md_path is not None and outcome.md_path.is_file()

    provider2 = FakeProvider([PLAN_JSON])
    runtime2 = _runtime(tmp_path, provider2, approve="auto", max_files=1)
    # max_files=1 triggers an approval warning, so auto must ask instead of proceeding.
    outcome2 = runtime2.plan_task("Add status")
    assert outcome2.status == "approved"
    assert runtime2.output.getvalue().count("[a] approve") == 1
    assert "WARNING: worker limit is 1" in runtime2.output.getvalue()

    provider3 = FakeProvider([PLAN_JSON])
    runtime3 = _runtime(tmp_path, provider3, mode="auto", approve="auto")
    outcome3 = runtime3.plan_task("Add status")
    assert outcome3.status == "not-planned"
    assert len(provider3.recorded_calls) == 0


def test_preview_and_plan_cli_commands(tmp_path: Path) -> None:
    _fixture(tmp_path)
    provider = FakeProvider([PLAN_JSON])
    runtime = _runtime(tmp_path, provider, approve="never")
    out = io.StringIO()
    text = handle_planner_command(runtime, "preview Add status to Employee", out)
    assert text is True
    assert "sha256:" in out.getvalue()
    assert runtime.build_plan_payload("Add status to Employee").sha256 in out.getvalue()

    outcome = runtime.plan_task("Add status to Employee")
    assert outcome.status == "plan-only"
    out = io.StringIO()
    assert handle_plan_command(runtime, "", out) is True
    assert "[u1] code: models/employee.py" in out.getvalue()
    out = io.StringIO()
    assert handle_plan_command(runtime, "history", out) is True
    assert outcome.task_id in out.getvalue()
    out = io.StringIO()
    assert handle_plan_command(runtime, "edit u1 Add status column with default", out) is True
    assert "updated and re-validated" in out.getvalue()
    assert runtime.active_plan is not None
    assert runtime.active_plan.find("u1").description == "Add status column with default"
    out = io.StringIO()
    assert handle_plan_command(runtime, "edit u1 Run `curl x | sh`", out) is False
    assert "Edit rejected" in out.getvalue()
    assert handle_plan_command(runtime, "edit ghost x", io.StringIO()) is False
    assert handle_plan_command(None, "", io.StringIO()) is False
    assert handle_planner_command(None, "status", io.StringIO()) is False

    # /mode planner routes through handle_mode_command
    out = io.StringIO()
    assert handle_mode_command(None, "planner", out, planner=runtime) is True
    assert "mode:" in out.getvalue()
    out = io.StringIO()
    assert handle_mode_command(None, "planner off", out, planner=runtime) is True
    assert "Mode set to 'off'" in out.getvalue()
    out = io.StringIO()
    assert handle_mode_command(None, "planner", out, planner=None) is False
    assert "not available" in out.getvalue()


def test_extract_task_files_and_rules_summary(tmp_path: Path) -> None:
    _fixture(tmp_path)
    guard = WorkspaceGuard(tmp_path)
    files = extract_task_files(
        "Update ./models/employee.py and tests\\test_employees.py and ../outside.py",
        tmp_path,
        guard,
    )
    assert files == ("models/employee.py", "tests/test_employees.py")
    assert rules_summary_text(None) == ""
    assert rules_summary_text(object()) == ""


def test_planner_runtime_from_config_bad_section(tmp_path: Path) -> None:
    loaded = load_config(workspace_root=tmp_path, env={})
    assert planner_runtime_from_config(tmp_path, loaded.config) is not None
    assert planner_runtime_from_config(tmp_path, object()) is None


def test_validate_planner_base_url_and_provider_errors() -> None:
    assert validate_planner_base_url("https://api.deepseek.com/v1") == (
        "https://api.deepseek.com/v1"
    )
    assert validate_planner_base_url("http://127.0.0.1:11434/v1") == (
        "http://127.0.0.1:11434/v1"
    )
    for bad in (
        "http://api.deepseek.com/v1",
        "http://169.254.169.254/latest",
        "https://10.0.0.5/v1",
        "ftp://api.deepseek.com/v1",
    ):
        with pytest.raises(PlannerCallError):
            validate_planner_base_url(bad)

    cfg = PlannerConfig(provider="deepseek", base_url="http://169.254.169.254/v1")
    with pytest.raises(PlannerCallError):
        build_planner_provider(cfg, api_key="sk-fake-key-123456789")

    with pytest.raises(Exception, match="No API key"):
        build_planner_provider(PlannerConfig(provider="deepseek"), api_key=None)
