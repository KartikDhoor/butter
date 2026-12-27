"""Planner prompt builder, cache-friendly ordering, and size tests (Session 8.4)."""

from __future__ import annotations

import json
from pathlib import Path

from butter.agent.prompts import estimate_tokens
from butter.planner.outbound import OutboundSection, build_outbound
from butter.planner.prompts import (
    PLAN_TARGET_TOKENS,
    PROMPT_VERSION,
    STABLE_TEMPLATES,
    PromptTemplateError,
    build_plan_prompt,
    build_repair_prompt,
    context_notes_budget_tokens,
    load_template,
    prefix_digest,
    stable_prefix,
)
from butter.planner.provider import PlannerConfig, build_planner_provider
from butter.session.audit import AuditLogger


def _fixture_repo(root: Path) -> tuple[str, ...]:
    files = (
        "models/employee.py",
        "schemas/employee.py",
        "routes/employees.py",
        "services/employees.py",
        "tests/test_employees.py",
    )
    for rel in files:
        target = root / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(
            f"class Employee{rel.count('/')}:\n"
            f"    def handle_{target.stem}(self, value: str) -> str:\n"
            f"        return value\n",
            encoding="utf-8",
        )
    return files


def test_templates_are_versioned_and_contain_json_contract() -> None:
    assert set(STABLE_TEMPLATES) == {
        "plan_system.md",
        "plan_contract.md",
        "plan_limits.md",
    }
    assert load_template("plan_system.md")
    contract = load_template("plan_contract.md")
    limits = load_template("plan_limits.md")
    assert "json" in contract.lower()
    assert "Example json answer:" in contract
    assert "worker handles at most" in limits
    assert "{{max_files_per_unit}}" not in stable_prefix()
    assert PROMPT_VERSION == "plan-1"
    assert context_notes_budget_tokens() == 200


def test_prefix_stable_across_two_calls_with_different_tasks(tmp_path: Path) -> None:
    files = _fixture_repo(tmp_path)
    first = build_plan_prompt(
        tmp_path,
        "Add status field to Employee",
        files[:2],
        rules_summary="- Always run tests",
    )
    second = build_plan_prompt(
        tmp_path,
        "Rename a different route",
        files[2:],
        rules_summary="- Always run tests",
    )
    assert first.system == second.system
    assert first.prefix_sha256 == second.prefix_sha256 == prefix_digest(first.system)
    assert first.sections[0].text != second.sections[0].text
    assert first.version == PROMPT_VERSION

    third = build_plan_prompt(
        tmp_path,
        "Third task",
        (),
        rules_summary="- Different rules",
        max_files_per_unit=3,
        instruction_style="goal_constraints",
    )
    assert third.prefix_sha256 != first.prefix_sha256
    assert "at most 3 file(s)" in third.system
    assert "goal_constraints instruction style" in third.system


def test_five_file_task_prompt_under_target(tmp_path: Path) -> None:
    files = _fixture_repo(tmp_path)
    prompt = build_plan_prompt(
        tmp_path,
        "Add a status field to the Employee model and propagate it through the "
        "schema, route, service, and tests.",
        files,
        rules_summary="- Keep API backward compatible",
    )
    assert prompt.tokens < PLAN_TARGET_TOKENS
    assert any(section.name == "outlines" for section in prompt.sections)
    assert prompt.sections[0].name == "task"
    assert prompt.sections[1].name == "outlines"


def test_outlines_trimmed_before_facts_via_outbound(tmp_path: Path) -> None:
    files = _fixture_repo(tmp_path)
    prompt = build_plan_prompt(
        tmp_path,
        "Refactor Employee",
        files,
        facts=[type("Fact", (), {"text": "project uses pytest", "tags": ()})()],
    )
    payload = build_outbound(
        tmp_path,
        "plan",
        prompt.system,
        prompt.sections,
        max_tokens=160,
        trim_order=("outlines", "facts"),
    )
    notes = " ".join(payload.notes)
    assert "outlines" in notes
    assert "facts" in notes
    assert notes.index("outlines") < notes.index("facts")


def test_missing_template_raises() -> None:
    try:
        load_template("does-not-exist.md")
    except PromptTemplateError as exc:
        assert "does-not-exist.md" in str(exc)
    else:
        raise AssertionError("Expected PromptTemplateError")


def test_repair_prompt_includes_errors_and_stable_prefix() -> None:
    prompt = build_repair_prompt(
        previous_plan_text='{"units":[]}',
        errors=["plan must contain at least one unit", "unit 1 path outside workspace"],
    )
    assert "plan must contain at least one unit" in prompt.sections[-1].text
    assert '{"units":[]}' in prompt.sections[0].text
    assert prompt.system == stable_prefix()


def test_planner_provider_uses_low_temperature_and_streaming_disabled() -> None:
    cfg = PlannerConfig(provider="deepseek", model="deepseek-chat", max_plan_tokens=4000)
    provider = build_planner_provider(cfg, api_key="sk-fake-test-key-123456789")
    assert provider.stream is False  # type: ignore[attr-defined]
    assert 0.0 <= provider.temperature <= 0.2  # type: ignore[attr-defined]
    assert provider.max_output == 4000  # type: ignore[attr-defined]
    assert provider.capabilities().streaming is False
    assert provider.base_url == "https://api.deepseek.com/v1"  # type: ignore[attr-defined]


def test_template_version_in_audit_event(tmp_path: Path) -> None:
    from butter.core import Message
    from butter.planner.provider import PlannerGateway
    from butter.providers.base import ChatResponse
    from butter.providers.fake import FakeProvider

    audit = AuditLogger(tmp_path)
    provider = FakeProvider([ChatResponse(message=Message(role="assistant", content="{}"))])
    gateway = PlannerGateway(
        provider,
        provider_name="deepseek",
        model="deepseek-chat",
        audit_logger=audit,
    )
    payload = build_outbound(
        tmp_path,
        "plan",
        stable_prefix(),
        (OutboundSection(name="task", text="Do work", trim=False),),
    )
    gateway.complete(payload)
    event = json.loads(audit.jsonl_path.read_text(encoding="utf-8").strip())
    assert event["prompt_version"] == PROMPT_VERSION
    assert (
        estimate_tokens(payload.system) + estimate_tokens(payload.user)
        == payload.tokens
    )
