"""Tests for Phase 8 Block B (Sessions 8.6-8.10): tiers, executor, review, escalation, report."""

from __future__ import annotations

import io
import json
import sqlite3
import threading
from contextlib import closing
from datetime import date
from pathlib import Path

import pytest

from butter.cli import build_agent, main
from butter.config import ButterConfig
from butter.core import Decision, Message, ToolCall, ToolResult
from butter.planner.config import planner_config_from
from butter.planner.consent import save_consent
from butter.planner.escalate import build_escalation_payload, escalate_stuck_unit
from butter.planner.executor import (
    MAX_UNIT_WINDOW_SHARE,
    PlannedTaskExecutor,
    build_unit_worker_prompt,
    order_units_by_dependency,
)
from butter.planner.prompts import build_plan_prompt
from butter.planner.provider import PlannerGateway
from butter.planner.report import (
    format_log_summary,
    format_planned_task_report,
    read_audit_records,
)
from butter.planner.review import (
    build_review_payload,
    parse_review_decision,
    run_review_pass,
)
from butter.planner.runtime import PlannerRuntime
from butter.planner.schema import Plan, PlanUnit
from butter.providers.base import ProviderUnavailable
from butter.providers.fake import FakeProvider
from butter.providers.presets import (
    TOOL_CALLING_OVERRIDES,
    apply_tool_calling_override,
    lookup_preset,
    worker_tier_for_preset,
)
from butter.session.audit import REDACTED, AuditLogger
from butter.usage.ledger import UsageEvent, UsageLedger


def _seed_consent(root: Path, provider: str = "deepseek", model: str = "deepseek-chat") -> None:
    save_consent(
        root,
        provider=provider,
        model=model,
        today=date(2026, 12, 27),
    )


# -- 8.6: Per-tier instruction styles ----------------------------------------


def test_presets_have_per_tier_instruction_styles_and_override_lowering() -> None:
    """7B/3B use exact_diff (1), 30B uses goal_constraints (3), cloud uses full_context (12)."""
    try:
        p7 = lookup_preset("7b")
        p30 = lookup_preset("30b")
        pcloud = lookup_preset("cloud")
        assert (p7.instruction_style, p7.max_files_per_task) == ("exact_diff", 1)
        assert (p30.instruction_style, p30.max_files_per_task) == ("goal_constraints", 3)
        assert (pcloud.instruction_style, pcloud.max_files_per_task) == ("full_context", 12)
        assert worker_tier_for_preset(p30, tool_call_ok="unreliable") == ("exact_diff", 1)

        apply_tool_calling_override(p30.name, "unreliable")
        lowered = lookup_preset("30b")
        assert (lowered.instruction_style, lowered.max_files_per_task) == ("exact_diff", 1)
    finally:
        TOOL_CALLING_OVERRIDES.clear()


def test_plan_prompt_changes_with_tier_and_runtime_repairs_limit_violation(
    tmp_path: Path,
) -> None:
    """Switching 7B vs 30B changes prompt; a 2-file unit for 7B triggers 1 repair retry."""
    (tmp_path / "a.py").write_text("def a():\n    return 1\n", encoding="utf-8")
    (tmp_path / "b.py").write_text("def b():\n    return 2\n", encoding="utf-8")

    p7 = build_plan_prompt(
        tmp_path,
        "Update a.py and b.py",
        ["a.py", "b.py"],
        max_files_per_unit=1,
        instruction_style="exact_diff",
    )
    p30 = build_plan_prompt(
        tmp_path,
        "Update a.py and b.py",
        ["a.py", "b.py"],
        max_files_per_unit=3,
        instruction_style="goal_constraints",
    )
    assert p7.prefix_sha256 != p30.prefix_sha256
    assert "exact_diff" in p7.system
    assert "goal_constraints" in p30.system

    _seed_consent(tmp_path)
    bad_plan = json.dumps(
        {
            "task": "Update both",
            "context_notes": "",
            "units": [
                {
                    "id": "u1",
                    "type": "code",
                    "files": ["a.py", "b.py"],
                    "description": "Edit both files at once",
                    "depends_on": [],
                }
            ],
        }
    )
    good_plan = json.dumps(
        {
            "task": "Update both",
            "context_notes": "",
            "units": [
                {
                    "id": "u1",
                    "type": "code",
                    "files": ["a.py"],
                    "description": "Update a.py",
                    "depends_on": [],
                },
                {
                    "id": "u2",
                    "type": "code",
                    "files": ["b.py"],
                    "description": "Update b.py",
                    "depends_on": ["u1"],
                },
            ],
        }
    )
    runtime = PlannerRuntime(
        tmp_path,
        planner_config_from(
            ButterConfig(
                planner_provider="deepseek",
                planner_model="deepseek-chat",
                planner_mode="always",
                planner_approve="auto",
            )
        ),
        provider=FakeProvider([bad_plan, good_plan]),
        input_fn=lambda _p: "",
        output=io.StringIO(),
        api_key="sk-fake-12345",
        max_files_per_unit=1,
        instruction_style="exact_diff",
    )
    outcome = runtime.plan_task("Update a.py and b.py", ["a.py", "b.py"])
    assert outcome.planned
    assert outcome.plan is not None
    assert len(outcome.plan.units) == 2


# -- 8.7: Executor loop, window budget, dependency blocking, cancel/resume ---


def test_executor_runs_units_under_window_cap_and_supports_task_undo(
    tmp_path: Path,
) -> None:
    """A 3-unit plan executes under 60% window, shares one task_id, and reverts via backup_store."""
    (tmp_path / "a.py").write_text("x = 1\n", encoding="utf-8")
    (tmp_path / "b.py").write_text("y = 2\n", encoding="utf-8")

    plan = Plan(
        task="Update a, b, and create c",
        context_notes="",
        units=(
            PlanUnit(
                id="u2",
                type="edit",
                files=("b.py",),
                description="Set y = 20",
                depends_on=("u1",),
            ),
            PlanUnit(id="u1", type="edit", files=("a.py",), description="Set x = 10"),
            PlanUnit(
                id="u3",
                type="create",
                files=("c.py",),
                description="Create c.py",
                depends_on=("u2",),
            ),
        ),
    )
    ordered = order_units_by_dependency(plan.units)
    assert [u.id for u in ordered] == ["u1", "u2", "u3"]

    prompt_txt, tok = build_unit_worker_prompt(
        tmp_path, ordered[0], goal=plan.task, window_tokens=8192
    )
    assert "untrusted" in prompt_txt.lower()
    assert tok <= int(8192 * MAX_UNIT_WINDOW_SHARE)

    # Also verify long descriptions are capped <= 60% of small windows
    huge_unit = PlanUnit(
        id="u-big", type="edit", files=("a.py",), description="word " * 2000
    )
    _, big_tok = build_unit_worker_prompt(
        tmp_path, huge_unit, goal=plan.task, window_tokens=1024
    )
    assert big_tok <= int(1024 * MAX_UNIT_WINDOW_SHARE) + 1

    worker = FakeProvider(
        [
            Message(
                role="assistant",
                content="",
                tool_calls=[
                    ToolCall(
                        id="c1",
                        name="edit_file",
                        arguments={"path": "a.py", "old_text": "x = 1", "new_text": "x = 10"},
                    )
                ],
            ),
            "u1 done",
            Message(
                role="assistant",
                content="",
                tool_calls=[
                    ToolCall(
                        id="c2",
                        name="edit_file",
                        arguments={"path": "b.py", "old_text": "y = 2", "new_text": "y = 20"},
                    )
                ],
            ),
            "u2 done",
            Message(
                role="assistant",
                content="",
                tool_calls=[
                    ToolCall(
                        id="c3",
                        name="write_file",
                        arguments={"path": "c.py", "content": "z = 30\n"},
                    )
                ],
            ),
            "u3 done",
        ]
    )
    agent = build_agent(workspace_path=tmp_path, provider=worker, mode="trusted")
    executor = PlannedTaskExecutor(agent, review_mode="off")
    res = executor.execute(plan, task_id="t-plan-1")

    assert res.status == "done"
    assert res.first_pass_units == 3
    assert (tmp_path / "a.py").read_text(encoding="utf-8") == "x = 10\n"
    assert (tmp_path / "b.py").read_text(encoding="utf-8") == "y = 20\n"
    assert (tmp_path / "c.py").read_text(encoding="utf-8") == "z = 30\n"

    # /undo --task reverts all 3 units (2 restores + 1 deletion)
    assert agent.backup_store is not None
    reverted, skipped = agent.backup_store.restore_task("t-plan-1")
    assert len(reverted) == 3
    assert skipped == []
    assert (tmp_path / "a.py").read_text(encoding="utf-8") == "x = 1\n"
    assert (tmp_path / "b.py").read_text(encoding="utf-8") == "y = 2\n"
    assert not (tmp_path / "c.py").exists()


def test_executor_marks_dependents_blocked_and_supports_cancel_resume(
    tmp_path: Path,
) -> None:
    """Stuck dependency blocks dependents; cancelled plan can resume from pending units."""
    plan = Plan(
        task="Two step task",
        context_notes="",
        units=(
            PlanUnit(id="u1", type="edit", files=("a.py",), description="Fail u1"),
            PlanUnit(
                id="u2",
                type="edit",
                files=("b.py",),
                description="Depends on u1",
                depends_on=("u1",),
            ),
        ),
    )
    # 3 consecutive identical tool failures -> stuck
    stuck_calls = [
        Message(
            role="assistant",
            content="",
            tool_calls=[
                ToolCall(id=f"c{i}", name="read_file", arguments={"path": "missing.py"})
            ],
        )
        for i in range(3)
    ]
    agent = build_agent(
        workspace_path=tmp_path,
        provider=FakeProvider(stuck_calls),
        mode="trusted",
    )
    res = PlannedTaskExecutor(agent).execute(plan, task_id="t-stuck")
    assert res.status == "blocked"
    assert [u.status for u in res.unit_results] == ["stuck", "blocked"]

    # Cancel before u1, then resume u2 after u1 already completed
    ev = threading.Event()
    ev.set()
    agent2 = build_agent(
        workspace_path=tmp_path,
        provider=FakeProvider(["u2 completed"]),
        mode="trusted",
    )
    cancelled = PlannedTaskExecutor(agent2).execute(
        plan, task_id="t-cancel", cancel_event=ev
    )
    assert cancelled.status == "cancelled"
    assert "resume" in cancelled.unit_results[0].message.lower()

    resumed = PlannedTaskExecutor(agent2).execute(
        plan, task_id="t-cancel", completed_units={"u1"}
    )
    assert resumed.status == "done"
    assert [u.unit_id for u in resumed.unit_results] == ["u2"]


# -- 8.8: Review pass --------------------------------------------------------


def test_review_decision_validation_and_fix_round_and_fallback(
    tmp_path: Path,
) -> None:
    """Review rejects bad JSON/over-limit instructions, fixes in round 1, and skips when down."""
    assert parse_review_decision('{"decision":"approve"}').decision == "approve"
    fenced = '```json\n{"decision":"fix","instructions":"Use x"}\n```'
    assert parse_review_decision(fenced).decision == "fix"
    with pytest.raises(ValueError, match="non-JSON"):
        parse_review_decision("looks good to me")
    with pytest.raises(ValueError, match="exceed"):
        parse_review_decision(
            json.dumps({"decision": "fix", "instructions": "word " * 200})
        )

    unit = PlanUnit(id="u1", type="edit", files=("app.py",), description="Fix bug")
    (tmp_path / "app.py").write_text("def f():\n    return 1\n", encoding="utf-8")

    # Outbound review payload masks secrets
    payload = build_review_payload(
        tmp_path,
        unit,
        "--- a/app.py\n+++ b/app.py\n+KEY='sk-secret-1234567890'",
        extra_secrets=("sk-secret-1234567890",),
    )
    assert "sk-secret-1234567890" not in payload.system
    assert "sk-secret-1234567890" not in payload.user

    _seed_consent(tmp_path)
    cfg = planner_config_from(
        ButterConfig(planner_provider="deepseek", planner_model="deepseek-chat")
    )
    gw = PlannerGateway(
        FakeProvider(
            [
                '{"decision":"fix","instructions":"Rename var a to total"}',
                '{"decision":"approve"}',
            ]
        ),
        provider_name=cfg.provider,
        model=cfg.model,
    )
    out = io.StringIO()
    fix_rounds: list[int] = []
    outcome = run_review_pass(
        tmp_path,
        gw,
        unit,
        lambda: "--- a/app.py\n+++ b/app.py\n+return a",
        lambda _instr, rnd: bool(fix_rounds.append(rnd) or True),
        output=out,
    )
    assert outcome.status == "fixed"
    assert outcome.rounds == 2
    assert fix_rounds == [1]

    # 2 failed fix rounds escalate to user prompt
    gw_esc = PlannerGateway(
        FakeProvider(
            [
                '{"decision":"fix","instructions":"Fix 1"}',
                '{"decision":"fix","instructions":"Fix 2"}',
            ]
        ),
        provider_name=cfg.provider,
        model=cfg.model,
    )
    esc = run_review_pass(
        tmp_path,
        gw_esc,
        unit,
        lambda: "--- diff ---",
        lambda _i, _r: True,
        input_fn=lambda _p: "k",
        output=io.StringIO(),
    )
    assert esc.status == "escalated"
    assert esc.message == "user_choice:k"

    # Planner down skips review with a notice
    class _DownProvider(FakeProvider):
        def chat(self, *args, **kwargs):  # type: ignore[override]
            raise ProviderUnavailable("down")

    gw_down = PlannerGateway(
        _DownProvider([]),
        provider_name=cfg.provider,
        model=cfg.model,
    )
    down_out = io.StringIO()
    skipped = run_review_pass(
        tmp_path,
        gw_down,
        unit,
        lambda: "--- diff ---",
        output=down_out,
    )
    assert skipped.status == "skipped"
    assert "Skipped" in down_out.getvalue()


# -- 8.9: Escalation using the failure ledger --------------------------------


def test_escalation_payload_cap_filtering_and_once_per_stuck_unit(
    tmp_path: Path,
) -> None:
    """Escalation payload filters secrets, caps at 2000 tokens, and recovers stuck unit once."""
    (tmp_path / "app.py").write_text("x = 1\n", encoding="utf-8")
    unit = PlanUnit(id="u1", type="code", files=("app.py",), description="Edit app.py")

    payload = build_escalation_payload(
        tmp_path,
        unit,
        error_class="EDIT_NO_MATCH",
        last_error="old_text not found; token=sk-secret-987654321",
        ladder_steps=("nearest_region",),
        nearest_region="1 | x = 1",
        extra_secrets=("sk-secret-987654321",),
    )
    assert payload.tokens <= 2000
    assert "sk-secret-987654321" not in payload.user
    assert REDACTED in payload.user

    _seed_consent(tmp_path)
    cfg = planner_config_from(
        ButterConfig(planner_provider="deepseek", planner_model="deepseek-chat")
    )
    audit = AuditLogger(tmp_path, session_id="s-esc")
    gw = PlannerGateway(
        FakeProvider(
            [
                json.dumps(
                    {
                        "id": "u1",
                        "files": ["app.py"],
                        "description": "Replace x = 1 with x = 2",
                        "depends_on": [],
                    }
                )
            ]
        ),
        provider_name=cfg.provider,
        model=cfg.model,
        audit_logger=audit,
    )
    esc = escalate_stuck_unit(
        tmp_path,
        gw,
        unit,
        error_class="EDIT_NO_MATCH",
        last_error="old_text not found",
        audit_logger=audit,
        task_id="t-1",
    )
    assert esc.status == "corrected"
    assert esc.corrected_unit is not None
    assert esc.corrected_unit.description == "Replace x = 1 with x = 2"


# -- 8.10: Actor-tagged audit logging, /log filters, report vs ledger --------


def test_actor_tagged_audit_log_filters_report_and_usage_stage_migration(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """/log filters by actor/task/unit, report matches UsageLedger, and old usage.db migrates."""
    audit = AuditLogger(tmp_path, session_id="s1")
    audit.set_context(actor="worker-model", task_id="t-10", unit_id="u1", stage="execute")
    audit.log_tool_call(
        "edit_file",
        {"path": "a.py"},
        Decision(allowed=True, reason="ok"),
        ToolResult(ok=True, output="ok"),
        "executed",
    )
    audit.log_event(
        "planner_call",
        {"stage": "plan"},
        actor="planner-model",
        task_id="t-10",
        unit_id="u1",
        stage="plan",
    )

    worker_recs = read_audit_records(audit.log_dir, actor="worker", task_id="t-10", unit_id="u1")
    assert len(worker_recs) == 1
    assert worker_recs[0]["actor"] == "worker-model"
    summary = format_log_summary(read_audit_records(audit.log_dir), last_only=True)
    assert "worker-model: 1" in summary
    assert "planner-model: 1" in summary

    # UsageDB without `stage` column auto-migrates cleanly
    home = tmp_path / "usage-home"
    home.mkdir(parents=True, exist_ok=True)
    legacy_db = home / "usage.db"
    with closing(sqlite3.connect(str(legacy_db))) as conn:
        conn.execute(
            "CREATE TABLE usage(id INTEGER PRIMARY KEY, ts TEXT, session TEXT, "
            "task_id TEXT, unit_id TEXT, actor TEXT, provider TEXT, model TEXT, "
            "input_tokens INTEGER, output_tokens INTEGER, cached_tokens INTEGER, "
            "wall_ms INTEGER, local INTEGER, cost_usd REAL, estimated INTEGER)"
        )
        conn.execute("CREATE TABLE meta(key TEXT PRIMARY KEY, value TEXT)")
        conn.commit()

    ledger = UsageLedger(home_dir=home)
    ledger.record(
        UsageEvent(
            ts="2026-12-27T12:00:00+00:00",
            session="s1",
            task_id="t-10",
            unit_id="u1",
            actor="planner-model",
            provider="deepseek",
            model="deepseek-chat",
            input_tokens=2000,
            output_tokens=500,
            cached_tokens=0,
            wall_ms=1000,
            local=False,
            cost_usd=0.005,
            estimated=False,
            stage="plan",
        )
    )
    ledger.record(
        UsageEvent(
            ts="2026-12-27T12:01:00+00:00",
            session="s1",
            task_id="t-10",
            unit_id="u1",
            actor="reviewer-model",
            provider="deepseek",
            model="deepseek-chat",
            input_tokens=1000,
            output_tokens=100,
            cached_tokens=0,
            wall_ms=500,
            local=False,
            cost_usd=0.002,
            estimated=False,
            stage="review",
        )
    )

    from butter.planner.executor import PlannedTaskResult, UnitExecutionResult

    pt_res = PlannedTaskResult(
        task_id="t-10",
        status="done",
        unit_results=(UnitExecutionResult(unit_id="u1", status="done"),),
        escalations_by_class={},
        first_pass_units=1,
        wall_ms=120000,
    )
    report = format_planned_task_report(
        pt_res,
        planner_model="deepseek-chat",
        worker_model="qwen2.5-coder:7b",
        usage_ledger=ledger,
    )
    assert "Planned by deepseek-chat (1 call, 2.5k tok)" in report
    assert "reviewed by deepseek-chat (1 calls, 1.1k tok)" in report
    assert "cloud cost $0.007" in report
    assert "/undo --task t-10 to revert" in report

    # /log --actor worker and /log --last in CLI
    scripted = iter(["/log --actor worker --task t-10", "/log --last", "exit"])
    monkeypatch.setattr("builtins.input", lambda _: next(scripted))
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr("butter.cli.OllamaProvider", lambda *a, **k: FakeProvider([]))
        assert main(["--workspace", str(tmp_path)]) == 0
    out = capsys.readouterr().out
    assert "[worker-model] tool_call" in out
    assert "Events by actor:" in out


def test_executor_escalation_unit_and_final_review_and_keyboard_interrupt(
    tmp_path: Path,
) -> None:
    """Cover PlannedTaskExecutor escalation recovery, unit/final review, and KeyboardInterrupt."""
    (tmp_path / "a.py").write_text("x = 1\n", encoding="utf-8")
    _seed_consent(tmp_path)
    cfg = planner_config_from(
        ButterConfig(planner_provider="deepseek", planner_model="deepseek-chat")
    )

    # 1. Stuck unit -> escalate -> corrected unit -> edit succeeds -> unit review fix -> approve
    plan = Plan(
        task="Update a.py",
        context_notes="",
        units=(PlanUnit(id="u1", type="code", files=("a.py",), description="Bad step"),),
    )
    stuck_calls = [
        Message(
            role="assistant",
            content="",
            tool_calls=[
                ToolCall(id=f"s{i}", name="read_file", arguments={"path": "nope.py"})
            ],
        )
        for i in range(3)
    ]
    fix_edit = Message(
        role="assistant",
        content="",
        tool_calls=[
            ToolCall(
                id="e1",
                name="edit_file",
                arguments={"path": "a.py", "old_text": "x = 1", "new_text": "x = 2"},
            )
        ],
    )
    fix2_edit = Message(
        role="assistant",
        content="",
        tool_calls=[
            ToolCall(
                id="e2",
                name="edit_file",
                arguments={"path": "a.py", "old_text": "x = 2", "new_text": "x = 3"},
            )
        ],
    )
    worker = FakeProvider([*stuck_calls, fix_edit, "edited", fix2_edit, "fixed"])
    gw = PlannerGateway(
        FakeProvider(
            [
                json.dumps(
                    {
                        "units": [
                            {
                                "id": "u1",
                                "type": "code",
                                "files": ["a.py"],
                                "description": "Set x = 2",
                                "depends_on": [],
                            }
                        ]
                    }
                ),
                '{"decision":"fix","instructions":"Set x = 3"}',
                '{"decision":"approve"}',
            ]
        ),
        provider_name=cfg.provider,
        model=cfg.model,
    )
    agent = build_agent(workspace_path=tmp_path, provider=worker, mode="trusted")
    res = PlannedTaskExecutor(
        agent, gateway=gw, review_mode="unit", output=io.StringIO()
    ).execute(plan, task_id="t-esc-rev")
    assert res.status == "done"
    assert res.fixed_units == 1
    assert res.unit_results[0].escalated is True
    assert res.unit_results[0].recovered is True
    assert (tmp_path / "a.py").read_text(encoding="utf-8") == "x = 3\n"

    # 2. Final review mode + KeyboardInterrupt branch
    read_a = Message(
        role="assistant",
        content="",
        tool_calls=[ToolCall(id="r1", name="read_file", arguments={"path": "a.py"})],
    )
    (tmp_path / "a.py").write_text("x = 2\n", encoding="utf-8")
    worker_final = FakeProvider([read_a, fix2_edit, "done"])
    gw_final = PlannerGateway(
        FakeProvider(['{"decision":"approve"}']),
        provider_name=cfg.provider,
        model=cfg.model,
    )
    agent_final = build_agent(workspace_path=tmp_path, provider=worker_final, mode="trusted")
    res_final = PlannedTaskExecutor(
        agent_final, gateway=gw_final, review_mode="final", output=io.StringIO()
    ).execute(plan, task_id="t-final")
    assert res_final.status == "done"
    assert res_final.review_calls == 1

    class _InterruptAgent:
        workspace_root = tmp_path
        checklist = None
        config = agent_final.config

        def run(self, *_a, **_kw):  # type: ignore[no-untyped-def]
            raise KeyboardInterrupt()

    interrupted = PlannedTaskExecutor(_InterruptAgent()).execute(plan, task_id="t-ki")
    assert interrupted.status == "cancelled"


def test_review_escalate_and_report_edge_cases(tmp_path: Path) -> None:
    """Cover invalid review/escalation inputs and empty/corrupt audit log paths."""
    with pytest.raises(ValueError, match="JSON object"):
        parse_review_decision("[1, 2]")
    with pytest.raises(ValueError, match="approve"):
        parse_review_decision('{"decision":"maybe"}')
    with pytest.raises(ValueError, match="non-empty"):
        parse_review_decision('{"decision":"fix","instructions":""}')

    _seed_consent(tmp_path)
    cfg = planner_config_from(
        ButterConfig(planner_provider="deepseek", planner_model="deepseek-chat")
    )
    unit = PlanUnit(id="u1", type="code", files=("a.py",), description="Edit a.py")

    # Empty diff approves without calling gateway
    gw_unused = PlannerGateway(FakeProvider([]), provider_name=cfg.provider, model=cfg.model)
    assert run_review_pass(tmp_path, gw_unused, unit, lambda: "   ").status == "approved"

    # Invalid JSON from reviewer skips review
    gw_bad = PlannerGateway(
        FakeProvider(["not json"]), provider_name=cfg.provider, model=cfg.model
    )
    assert (
        run_review_pass(
            tmp_path, gw_bad, unit, lambda: "--- a\n+++ b", output=io.StringIO()
        ).status
        == "skipped"
    )

    # Escalation provider down & invalid unit JSON
    class _Down(FakeProvider):
        def chat(self, *args, **kwargs):  # type: ignore[override]
            raise ProviderUnavailable("down")

    gw_down = PlannerGateway(_Down([]), provider_name=cfg.provider, model=cfg.model)
    assert (
        escalate_stuck_unit(
            tmp_path, gw_down, unit, error_class="UNKNOWN", last_error="err"
        ).status
        == "skipped"
    )
    gw_bad_esc = PlannerGateway(
        FakeProvider(["{bad"]), provider_name=cfg.provider, model=cfg.model
    )
    assert (
        escalate_stuck_unit(
            tmp_path, gw_bad_esc, unit, error_class="UNKNOWN", last_error="err"
        ).status
        == "failed"
    )

    # Report & audit reader edge cases
    assert read_audit_records(tmp_path / "missing-dir") == []
    log_dir = tmp_path / ".butter" / "log"
    log_dir.mkdir(parents=True, exist_ok=True)
    (log_dir / "bad.jsonl").write_text("\nnot-json\n[1]\n", encoding="utf-8")
    assert read_audit_records(log_dir) == []
    assert "No matching audit events" in format_log_summary([])

