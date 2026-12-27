"""Tests for Phase 8 Block C: budget guard (8.11), routing (8.12), stage usage (8.13)."""

from __future__ import annotations

import io
from datetime import datetime, timedelta, timezone, tzinfo
from pathlib import Path
from types import SimpleNamespace

import pytest

from butter.cli import handle_usage_command
from butter.core import Message
from butter.planner.executor import PlannedTaskExecutor
from butter.planner.outbound import OutboundSection, build_outbound
from butter.planner.provider import BudgetExceededError, PlannerGateway
from butter.planner.router import (
    confirm_peak_pricing,
    is_peak_now,
    next_off_peak_local,
    record_routing_outcome,
    route_task,
)
from butter.planner.schema import Plan, PlanUnit
from butter.providers.base import ChatResponse as ProviderResponse
from butter.providers.base import Usage
from butter.tools.backups import BackupStore
from butter.usage.ledger import Pricing, UsageEvent, UsageLedger
from butter.usage.stages import (
    BudgetGuard,
    aggregate_by_stage,
    aggregate_by_template_version,
    compute_task_variance,
    format_break_even_line,
    format_cost_display,
    format_stage_usage_report,
    format_variance_report,
    median_variance_error_pct,
    stage_csv_text,
)


class _ScriptedProvider:
    def __init__(self, responses: list[ProviderResponse]) -> None:
        self._responses = list(responses)
        self.calls = 0

    def chat(self, messages: list[Message], tools=None) -> ProviderResponse:
        del messages, tools
        self.calls += 1
        if not self._responses:
            return ProviderResponse(
                message=Message(role="assistant", content='{"decision": "approve"}'),
                finish_reason="stop",
                usage=Usage(prompt_tokens=10, completion_tokens=5, cached_tokens=2),
            )
        return self._responses.pop(0)


class _FakeAudit:
    def __init__(self) -> None:
        self.events: list[tuple[str, dict]] = []

    def log_event(self, kind: str, data: dict) -> None:
        self.events.append((kind, data))


class _FakeAgent:
    def __init__(self, ws: Path, outcomes: list[str] | None = None) -> None:
        self.workspace_root = ws
        self.config = SimpleNamespace(context_window_tokens=8192)
        self.outcomes = list(outcomes or [])
        self.runs: list[tuple[str, str | None]] = []
        self.checklist = None
        self.backup_store = None
        self.audit_logger = None

    def run(
        self,
        prompt: str,
        *,
        reset: bool = False,
        cancel_event=None,
        task_id: str | None = None,
        unit_id: str | None = None,
        manage_plan_lifecycle: bool = True,
    ):
        del prompt, reset, cancel_event, task_id, manage_plan_lifecycle
        self.runs.append((unit_id or "", "done"))
        reason = self.outcomes.pop(0) if self.outcomes else "done"
        return SimpleNamespace(
            finish_reason=reason, turns=1, tool_calls_count=1, text=""
        )


def _ledger(tmp_path: Path, *, daily_cap: float = 0.0, weekly: int = 0) -> UsageLedger:
    return UsageLedger(
        jsonl_path=tmp_path / "usage.jsonl",
        db_path=tmp_path / "usage.db",
        pricing={
            "deepseek-chat": Pricing(
                input_per_mtok=1.0,
                cached_input_per_mtok=0.25,
                output_per_mtok=2.0,
                peak_hours="00:30-16:30",
                off_peak_factor=0.5,
            )
        },
        daily_usd_cap=daily_cap,
        weekly_token_budget=weekly,
    )


# -- Session 8.11: Budget guard ---------------------------------------------


def test_budget_guard_thresholds_unpriced_and_local_bypass(tmp_path: Path) -> None:
    ledger = _ledger(tmp_path, daily_cap=0.05, weekly=1000)
    now_iso = datetime.now(timezone.utc).isoformat()
    ledger.record(
        UsageEvent(
            ts=now_iso,
            session="s1",
            task_id="t0",
            unit_id=None,
            actor="planner",
            provider="deepseek",
            model="deepseek-chat",
            input_tokens=850,
            output_tokens=0,
            cached_tokens=0,
            wall_ms=10,
            local=False,
            cost_usd=0.045,
            estimated=False,
            stage="plan",
        )
    )
    guard = BudgetGuard(
        ledger=ledger,
        max_plan_tokens=500,
        max_task_tokens=100,
        daily_usd_cap=0.05,
        weekly_token_budget=1000,
    )
    assert guard.weekly_banner_warning() is not None

    # Unpriced model still enforces token caps and formats as 'unpriced'
    unpriced_guard = BudgetGuard(
        ledger=ledger,
        max_plan_tokens=500,
        max_task_tokens=100,
    )
    ok = unpriced_guard.check_pre_call(
        stage="plan",
        payload_tokens=40,
        max_output_tokens=45,
        model="unknown-cloud",
        local=False,
    )
    assert ok.allowed
    assert ok.unpriced
    assert format_cost_display(ok.estimated_cost_usd, unpriced=ok.unpriced) == "unpriced"
    assert any("80%" in w for w in ok.warnings)

    # Daily USD cap refuses cloud call when projected spend exceeds cap
    ledger.record(
        UsageEvent(
            ts=now_iso,
            session="s1",
            task_id="t0",
            unit_id=None,
            actor="planner",
            provider="deepseek",
            model="deepseek-chat",
            input_tokens=10,
            output_tokens=0,
            cached_tokens=0,
            wall_ms=10,
            local=False,
            cost_usd=0.05,
            estimated=False,
            stage="plan",
        )
    )
    cloud_denied = guard.check_pre_call(
        stage="review",
        payload_tokens=10,
        max_output_tokens=10,
        model="deepseek-chat",
        local=False,
    )
    assert not cloud_denied.allowed
    assert "daily_usd_cap" in cloud_denied.reason

    # Local work is still allowed even when daily USD cap is full
    local_ok = guard.check_pre_call(
        stage="unit",
        payload_tokens=5000,
        max_output_tokens=1000,
        model="qwen2.5-coder:7b",
        local=True,
    )
    assert local_ok.allowed


def test_gateway_records_estimated_vs_actual_and_blocks_on_cap(tmp_path: Path) -> None:
    ledger = _ledger(tmp_path)
    guard = BudgetGuard(ledger=ledger, max_task_tokens=200)
    provider = _ScriptedProvider(
        [
            ProviderResponse(
                message=Message(role="assistant", content="ok"),
                finish_reason="stop",
                usage=None,
            ),
            ProviderResponse(
                message=Message(role="assistant", content='{"decision": "approve"}'),
                finish_reason="stop",
                usage=Usage(prompt_tokens=40, completion_tokens=20, cached_tokens=10),
            ),
        ]
    )
    gw = PlannerGateway(
        provider,
        provider_name="deepseek",
        model="deepseek-chat",
        usage_ledger=ledger,
        task_id="t1",
        budget_guard=guard,
        max_output_tokens=50,
    )
    payload = build_outbound(
        tmp_path,
        "plan",
        "sys",
        (OutboundSection(name="u", text="hello world", trim=False),),
    )
    r1 = gw.complete(payload, stage="plan")
    assert r1.estimated_usage is True
    r2 = gw.complete(payload, stage="review")
    assert r2.estimated_usage is False

    events = ledger.query_events()
    assert [e.estimated for e in events] == [True, False]
    assert [e.stage for e in events] == ["plan", "review"]

    # Next call exceeds max_task_tokens=200 -> BudgetExceededError before provider.chat
    guard.task_cloud_tokens = 180
    with pytest.raises(BudgetExceededError):
        gw.complete(payload, stage="review")
    assert provider.calls == 2


def test_mid_task_budget_trip_finishes_unit2_and_continues_solo(
    tmp_path: Path,
) -> None:
    ws = tmp_path / "ws"
    ws.mkdir()
    store = BackupStore(ws)
    for i in range(1, 6):
        fp = ws / f"f{i}.py"
        fp.write_text(f"x = {i}\n", encoding="utf-8")
        store.create_backup(fp, task_id="t5")
        fp.write_text(f"x = {i + 10}\n", encoding="utf-8")

    ledger = _ledger(tmp_path)
    # Allow 2 review calls (70 actual tokens each = 140), trip on unit 3
    guard = BudgetGuard(ledger=ledger, max_task_tokens=240)
    provider = _ScriptedProvider(
        [
            ProviderResponse(
                message=Message(role="assistant", content='{"decision": "approve"}'),
                finish_reason="stop",
                usage=Usage(prompt_tokens=60, completion_tokens=10, cached_tokens=0),
            ),
            ProviderResponse(
                message=Message(role="assistant", content='{"decision": "approve"}'),
                finish_reason="stop",
                usage=Usage(prompt_tokens=60, completion_tokens=10, cached_tokens=0),
            ),
        ]
    )
    gw = PlannerGateway(
        provider,
        provider_name="deepseek",
        model="deepseek-chat",
        usage_ledger=ledger,
        task_id="t5",
        budget_guard=guard,
        max_output_tokens=20,
    )
    units = tuple(
        PlanUnit(
            id=f"u{i}",
            type="code",
            files=(f"f{i}.py",),
            description=f"update f{i}.py",
        )
        for i in range(1, 6)
    )
    plan = Plan(task="five units", context_notes="", units=units)
    agent = _FakeAgent(ws)
    agent.backup_store = store
    out = io.StringIO()
    executor = PlannedTaskExecutor(
        agent, gateway=gw, review_mode="unit", output=out
    )
    result = executor.execute(plan, task_id="t5")

    assert result.status == "done"
    assert [u.unit_id for u in result.unit_results] == ["u1", "u2", "u3", "u4", "u5"]
    assert all(u.status == "done" for u in result.unit_results)
    assert result.budget_fallback_reason != ""
    assert out.getvalue().count("Budget limit reached") == 1
    # Only 2 review calls were made; u3..u5 ran solo without review calls
    assert provider.calls == 2


# -- Session 8.12: Routing corpus and peak window ---------------------------


@pytest.mark.parametrize(
    ("task", "mode", "prior_failed", "expected_route"),
    [
        ("fix bug in app.py", "auto", False, "worker"),
        ("explain how src/main.py works", "auto", False, "worker"),
        ("add docstring to utils.py", "auto", False, "worker"),
        ("run tests for test_cli.py", "auto", False, "worker"),
        ("update README.md typo", "auto", False, "worker"),
        ("check config.toml port", "auto", False, "worker"),
        ("format parser.py", "auto", False, "worker"),
        ("optimize helper in math_ops.py", "auto", False, "worker"),
        ("remove unused import from cli.py", "auto", False, "worker"),
        ("inspect schema.py", "auto", False, "worker"),
        ("what does this repo do", "auto", False, "worker"),
        ("list TODO comments", "auto", False, "worker"),
        ("update a.py and b.py", "auto", False, "planner"),
        ("sync src/a.py with tests/test_a.py", "auto", False, "planner"),
        ("move logic from old.py to new.py", "auto", False, "planner"),
        ("wire foo.py, bar.py, and baz.py", "auto", False, "planner"),
        ("refactor across the auth module", "auto", False, "planner"),
        ("rename UserId and update callers", "auto", False, "planner"),
        ("add field and propagate through models", "auto", False, "planner"),
        ("clean imports across all files", "auto", False, "planner"),
        ("update license header across multiple files", "auto", False, "planner"),
        ("adjust logging in all files", "auto", False, "planner"),
        ("continue with a broader scope", "auto", True, "planner"),
        ("continue with a broader scope", "auto", False, "worker"),
        ("update a.py and b.py", "off", False, "worker"),
        ("refactor across modules", "off", False, "worker"),
        ("fix typo in a.py", "always", False, "planner"),
        ("explain main.py", "always", False, "planner"),
        ("patch src/x/y.py and src/x/z.py", "auto", False, "planner"),
        ("write unit tests in tests/test_x.py", "auto", False, "worker"),
    ],
)
def test_routing_corpus_30_phrasings(
    task: str, mode: str, prior_failed: bool, expected_route: str
) -> None:
    decision = route_task(task, mode=mode, prior_worker_failed=prior_failed)
    assert decision.route == expected_route
    assert decision.reason


def test_routing_accuracy_logging_and_peak_timezones() -> None:
    audit = _FakeAudit()
    dec = route_task("update a.py and b.py", mode="auto")
    record_routing_outcome(
        audit, task_id="t11", decision=dec, succeeded=True, wasted_turns=1
    )
    assert audit.events[0][0] == "routing_outcome"
    assert audit.events[0][1]["reason"].startswith("multi-file:")

    # DeepSeek peak 00:30-16:30 UTC
    peak_moment = datetime(2027, 4, 24, 10, 0, tzinfo=timezone.utc)  # Saturday
    assert is_peak_now("00:30-16:30", now=peak_moment) is True
    ist = timezone(timedelta(hours=5, minutes=30), "IST")
    off_ist = next_off_peak_local("00:30-16:30", now=peak_moment, tz=ist)
    assert off_ist is not None
    assert (off_ist.hour, off_ist.minute) == (22, 0)  # 16:30 UTC = 22:00 IST

    class _SimpleDST(tzinfo):
        """Minimal DST tzinfo (EDT UTC-4 in Apr-Oct, EST UTC-5 otherwise)."""

        def utcoffset(self, dt):
            dst = self.dst(dt)
            return timedelta(hours=-5) + dst

        def dst(self, dt):
            if dt is not None and 4 <= dt.month <= 10:
                return timedelta(hours=1)
            return timedelta(0)

        def tzname(self, dt):
            return "EDT" if self.dst(dt) else "EST"

    # DST transition weekend in US Eastern (EDT UTC-4 in April)
    off_ny = next_off_peak_local(
        "00:30-16:30", now=peak_moment, tz=_SimpleDST()
    )
    assert off_ny is not None
    assert (off_ny.hour, off_ny.minute) == (12, 30)

    # Standard time in US Eastern (EST UTC-5 in January)
    winter = datetime(2027, 1, 10, 10, 0, tzinfo=timezone.utc)
    off_ny_winter = next_off_peak_local(
        "00:30-16:30", now=winter, tz=_SimpleDST()
    )
    assert off_ny_winter is not None
    assert (off_ny_winter.hour, off_ny_winter.minute) == (11, 30)

    out = io.StringIO()
    assert confirm_peak_pricing(
        "00:30-16:30",
        warn_peak=True,
        now=peak_moment,
        input_fn=lambda _p: "n",
        output=out,
    ) is False
    assert "Next off-peak start" in out.getvalue()


# -- Session 8.13: Stage-level cost instrumentation -------------------------


def test_stage_aggregation_variance_csv_and_cli(tmp_path: Path) -> None:
    ledger = _ledger(tmp_path)
    now_iso = datetime.now(timezone.utc).isoformat()
    stages = [
        ("plan", "planner", "v1", 100, 40, 20, 0.002, True),
        ("unit", "worker", "v1", 200, 50, 0, 0.0, False),
        ("review", "reviewer", "v1", 120, 20, 60, 0.001, False),
        ("escalate", "planner", "v2", 80, 30, 40, 0.0015, False),
    ]
    for stage, actor, ver, inp, out_t, cached, cost, est in stages:
        ledger.record(
            UsageEvent(
                ts=now_iso,
                session="s1",
                task_id="t-1",
                unit_id="u1" if stage != "plan" else None,
                actor=actor,
                provider="deepseek" if actor != "worker" else "ollama",
                model="deepseek-chat" if actor != "worker" else "qwen2.5-coder:7b",
                input_tokens=inp,
                output_tokens=out_t,
                cached_tokens=cached,
                wall_ms=250,
                local=(actor == "worker"),
                cost_usd=cost,
                estimated=est,
                stage=stage,
                peak=True,
                template_version=ver,
            )
        )

    # Rebuild DB from JSONL and verify stage fields survive
    ledger.db_path.unlink()
    rebuilt = ledger.rebuild()
    assert rebuilt == 4
    events = ledger.query_events()
    assert len(events) == 4
    assert {e.stage for e in events} == {"plan", "unit", "review", "escalate"}
    assert all(e.peak is True for e in events)

    stage_rows = aggregate_by_stage(events)
    assert {r.stage for r in stage_rows} == {"plan", "unit", "review", "escalate"}
    assert sum(r.calls for r in stage_rows) == 4

    tmpl_rows = aggregate_by_template_version(events)
    assert [r.template_version for r in tmpl_rows] == ["v1", "v2"]

    variances = compute_task_variance(events)
    assert len(variances) == 1
    assert median_variance_error_pct(variances) is not None
    assert "Variance report" in format_variance_report(variances)
    assert "Break-even:" in format_break_even_line(0.007, 12.5)
    assert "no solo baseline" in format_break_even_line(0.007, None)

    csv_text = stage_csv_text(events)
    assert "template_version" in csv_text
    assert "escalate" in csv_text

    # /usage --by-stage
    agent = SimpleNamespace(usage_ledger=ledger)
    out = io.StringIO()
    assert handle_usage_command(agent, "--by-stage", output=out) is True
    rendered = out.getvalue()
    assert "Usage by stage" in rendered
    assert "Prompt template cache-hit share" in rendered
    assert format_stage_usage_report(stage_rows, stage_rows, tmpl_rows)
    assert "no task usage events" in format_variance_report([])
    assert median_variance_error_pct([]) is None
    assert "Usage by stage" in format_stage_usage_report([], [], [])

    # Also test max_plan_tokens and weekly_token_budget refusal
    plan_cap = BudgetGuard(ledger=ledger, max_plan_tokens=20, weekly_token_budget=10)
    assert not plan_cap.check_pre_call(
        stage="plan", payload_tokens=15, max_output_tokens=10, model="deepseek-chat", local=False
    ).allowed
    week_cap = BudgetGuard(ledger=ledger, weekly_token_budget=10)
    assert not week_cap.check_pre_call(
        stage="review", payload_tokens=5, max_output_tokens=10, model="deepseek-chat", local=False
    ).allowed
    week_cap.record_actual(tokens=10, cost_usd=0.0, local=True)

    # Extra branch coverage for BudgetGuard & StageRow helpers
    direct_guard = BudgetGuard(
        ledger=ledger,
        pricing={"m": Pricing(input_per_mtok=1.0, output_per_mtok=1.0)},
        daily_usd_cap=10.0,
        weekly_token_budget=100000,
    )
    assert direct_guard.weekly_banner_warning() is None
    assert BudgetGuard(ledger=ledger, weekly_token_budget=0).weekly_banner_warning() is None
    dec_direct = direct_guard.check_pre_call(
        stage="plan", payload_tokens=100, max_output_tokens=50, model="m", local=False
    )
    assert dec_direct.allowed
    assert format_cost_display(0.1234, unpriced=False) == "$0.1234"
    assert stage_rows[0].tokens >= 0
    assert stage_rows[0].cache_hit_share >= 0.0
    zero_row = aggregate_by_stage(
        [
            UsageEvent(
                ts=now_iso,
                session="s",
                task_id="",
                unit_id=None,
                actor="worker",
                provider="ollama",
                model="qwen",
                input_tokens=0,
                output_tokens=0,
                cached_tokens=0,
                wall_ms=1,
                local=True,
                cost_usd=0.0,
                estimated=True,
                stage="unit",
                template_version="v0",
            )
        ]
    )[0]
    assert zero_row.cache_hit_share == 0.0
    assert aggregate_by_template_version(
        [
            UsageEvent(
                ts=now_iso,
                session="s",
                task_id="t-zero",
                unit_id=None,
                actor="worker",
                provider="ollama",
                model="qwen",
                input_tokens=0,
                output_tokens=0,
                cached_tokens=0,
                wall_ms=1,
                local=True,
                cost_usd=0.0,
                estimated=True,
                stage="unit",
                template_version="v0",
            )
        ]
    )[0].cache_hit_share == 0.0
    zero_var = compute_task_variance(
        [
            UsageEvent(
                ts=now_iso,
                session="s",
                task_id="",
                unit_id=None,
                actor="worker",
                provider="ollama",
                model="qwen",
                input_tokens=0,
                output_tokens=0,
                cached_tokens=0,
                wall_ms=1,
                local=True,
                cost_usd=0.0,
                estimated=True,
            ),
            UsageEvent(
                ts=now_iso,
                session="s",
                task_id="t-zero",
                unit_id=None,
                actor="worker",
                provider="ollama",
                model="qwen",
                input_tokens=0,
                output_tokens=0,
                cached_tokens=0,
                wall_ms=1,
                local=True,
                cost_usd=0.0,
                estimated=True,
            ),
            UsageEvent(
                ts=now_iso,
                session="s",
                task_id="t-zero",
                unit_id=None,
                actor="worker",
                provider="ollama",
                model="qwen",
                input_tokens=0,
                output_tokens=0,
                cached_tokens=0,
                wall_ms=1,
                local=True,
                cost_usd=0.0,
                estimated=False,
            ),
        ]
    )
    assert zero_var[0].error_pct == 0.0
