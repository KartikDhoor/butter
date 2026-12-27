"""Tests for the usage ledger, pricing, budgets, and /usage (Session 7.18)."""

from __future__ import annotations

import io
import json
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from butter.agent.loop import Agent
from butter.cli import build_agent, handle_usage_command, main
from butter.config import load_config
from butter.core import Message
from butter.providers.base import ChatResponse
from butter.providers.fake import FakeProvider
from butter.usage import (
    CSV_HEADER,
    Pricing,
    UsageEvent,
    UsageLedger,
    estimate_cost,
    format_budget_status,
    format_usage_footer,
    format_usage_report,
    in_peak_window,
    provider_is_local,
)


def _event(
    *,
    ts: str | None = None,
    session: str = "s1",
    task_id: str = "t-1",
    actor: str = "worker",
    provider: str = "deepseek",
    model: str = "deepseek-flash",
    input_tokens: int = 1000,
    output_tokens: int = 500,
    cached_tokens: int = 0,
    wall_ms: int = 2000,
    local: bool = False,
    cost_usd: float = 0.0,
    estimated: bool = False,
) -> UsageEvent:
    return UsageEvent(
        ts=ts or datetime.now(timezone.utc).isoformat(),
        session=session,
        task_id=task_id,
        unit_id=None,
        actor=actor,
        provider=provider,
        model=model,
        input_tokens=input_tokens,
        output_tokens=output_tokens,
        cached_tokens=cached_tokens,
        wall_ms=wall_ms,
        local=local,
        cost_usd=cost_usd,
        estimated=estimated,
    )


PRICING = {
    "deepseek-flash": {
        "input": 0.30,
        "cached_input": 0.006,
        "output": 1.20,
    }
}


def _ledger(tmp_path: Path, **kwargs: object) -> UsageLedger:
    return UsageLedger(home_dir=tmp_path / "home", pricing=PRICING, **kwargs)  # type: ignore[arg-type]


# -- cost arithmetic ----------------------------------------------------------


def test_cost_arithmetic_plain_call() -> None:
    pricing = Pricing.from_mapping(PRICING["deepseek-flash"])
    cost = estimate_cost(
        pricing,
        input_tokens=1_000_000,
        cached_tokens=0,
        output_tokens=500_000,
        ts="2026-04-01T12:00:00",
        local=False,
    )
    assert cost == pytest.approx(0.90, abs=1e-9)


def test_cost_arithmetic_cache_hit_uses_cached_rate() -> None:
    pricing = Pricing.from_mapping(PRICING["deepseek-flash"])
    cost = estimate_cost(
        pricing,
        input_tokens=1_000_000,
        cached_tokens=400_000,
        output_tokens=0,
        ts="2026-04-01T12:00:00",
        local=False,
    )
    assert cost == pytest.approx(0.1824, abs=1e-9)


def test_cost_is_zero_for_local_calls_even_with_pricing() -> None:
    pricing = Pricing.from_mapping(PRICING["deepseek-flash"])
    cost = estimate_cost(
        pricing,
        input_tokens=5_000_000,
        cached_tokens=0,
        output_tokens=5_000_000,
        ts="2026-04-01T12:00:00",
        local=True,
    )
    assert cost == 0.0


def test_cost_zero_without_a_pricing_entry() -> None:
    cost = estimate_cost(
        None,
        input_tokens=1000,
        cached_tokens=0,
        output_tokens=1000,
        ts="2026-04-01T12:00:00",
        local=False,
    )
    assert cost == 0.0


def test_peak_and_off_peak_hours() -> None:
    pricing = Pricing.from_mapping(
        {**PRICING["deepseek-flash"], "peak_hours": "08:00-20:00"}
    )
    peak = estimate_cost(
        pricing,
        input_tokens=1_000_000,
        cached_tokens=0,
        output_tokens=0,
        ts="2026-04-01T12:00:00",
        local=False,
    )
    off_peak = estimate_cost(
        pricing,
        input_tokens=1_000_000,
        cached_tokens=0,
        output_tokens=0,
        ts="2026-04-01T02:00:00",
        local=False,
    )
    assert peak == pytest.approx(0.30, abs=1e-9)
    assert off_peak == pytest.approx(0.15, abs=1e-9)
    assert in_peak_window("2026-04-01T12:00:00", "08:00-20:00") is True
    assert in_peak_window("2026-04-01T02:00:00", "08:00-20:00") is False
    # A wrap-around window keeps the late and early hours.
    assert in_peak_window("2026-04-01T23:00:00", "22:00-06:00") is True
    assert in_peak_window("2026-04-01T05:59:00", "22:00-06:00") is True
    assert in_peak_window("2026-04-01T12:00:00", "22:00-06:00") is False


def test_invalid_peak_window_treats_all_hours_as_peak() -> None:
    assert in_peak_window("2026-04-01T03:00:00", "not-a-window") is True
    assert in_peak_window("2026-04-01T03:00:00", "") is True


def test_ledger_prices_events_from_config_and_rounds_to_six_decimals(
    tmp_path: Path,
) -> None:
    ledger = _ledger(tmp_path)
    priced = ledger.record(_event(input_tokens=2300, output_tokens=186))
    assert priced.cost_usd == pytest.approx(0.000913, abs=1e-6)
    events = ledger.read_events()
    assert len(events) == 1
    assert events[0].cost_usd == pytest.approx(0.000913, abs=1e-6)


# -- privacy ------------------------------------------------------------------


def test_jsonl_schema_and_privacy(tmp_path: Path) -> None:
    ledger = _ledger(tmp_path)
    ledger.record(
        _event(
            input_tokens=12,
            output_tokens=34,
            cached_tokens=5,
            estimated=True,
        )
    )
    lines = ledger.jsonl_path.read_text(encoding="utf-8").strip().splitlines()
    assert len(lines) == 1
    record = json.loads(lines[0])
    assert set(record) == set(CSV_HEADER)
    assert record["input_tokens"] == 12
    assert record["output_tokens"] == 34
    assert record["cached_tokens"] == 5
    assert record["local"] is False
    assert record["estimated"] is True
    serialized = lines[0].lower()
    for forbidden in ("prompt", "content", "path", "messages", "secret"):
        assert forbidden not in serialized


# -- reports and footer -------------------------------------------------------


def test_report_groups_by_actor_and_model(tmp_path: Path) -> None:
    ledger = _ledger(tmp_path)
    ledger.record(_event(input_tokens=100, output_tokens=50, wall_ms=1000))
    ledger.record(
        _event(
            model="qwen2.5-coder-7b-q4",
            provider="llama",
            local=True,
            input_tokens=200,
            output_tokens=100,
            wall_ms=2000,
        )
    )
    ledger.record(_event(actor="system", input_tokens=10, output_tokens=10))
    report = ledger.report(days=1)
    assert report.calls == 3
    assert report.input_tokens == 310
    assert report.output_tokens == 160
    assert report.cloud_tokens == 170
    assert report.local_tokens == 300
    assert report.cost_usd > 0
    actors = {group.key: group for group in report.by_actor}
    assert set(actors) == {"worker", "system"}
    assert actors["worker"].calls == 2
    models = {group.key: group for group in report.by_model}
    assert set(models) == {"deepseek-flash", "qwen2.5-coder-7b-q4"}
    local_model = models["qwen2.5-coder-7b-q4"]
    assert local_model.cost_usd == 0.0
    assert local_model.tokens_per_second == pytest.approx(50.0)


def test_footer_line_format_and_80_percent_warning(tmp_path: Path) -> None:
    assert (
        format_usage_footer(18_000, 9_000, 0.008).text
        == "local 18k tok · cloud 9k tok · $0.008"
    )
    ledger = UsageLedger(
        home_dir=tmp_path / "home", weekly_token_budget=1000
    )
    ledger.record(_event(input_tokens=325, output_tokens=100, local=True))
    footer = ledger.session_footer("s1")
    assert footer.level == "ok"
    ledger.record(_event(input_tokens=325, output_tokens=100, local=True))
    footer = ledger.session_footer("s1")
    assert footer.level == "warn"
    assert ledger.budget().weekly_ratio >= 0.8
    ledger.record(_event(input_tokens=100, output_tokens=100, local=True))
    assert ledger.session_footer("s1").level == "cap"


# -- budgets and the cloud guard ---------------------------------------------


class RecordingProvider(FakeProvider):
    """FakeProvider that reports a chosen name and local flag."""

    def __init__(self, *, name: str, model_name: str = "fake-model", **kwargs: object):
        super().__init__(**kwargs)  # type: ignore[arg-type]
        self.name = name
        self.model_name = model_name
        self.model = model_name


def test_daily_cap_refuses_cloud_and_allows_local(tmp_path: Path) -> None:
    ledger = UsageLedger(
        home_dir=tmp_path / "home", pricing=PRICING, daily_usd_cap=0.01
    )
    ledger.record(_event(input_tokens=100_000, output_tokens=100_000))
    assert ledger.budget().level == "cap"

    cloud = RecordingProvider(name="deepseek", responses=["should not run"])
    cloud_agent = build_agent(
        model="deepseek-flash",
        workspace_path=tmp_path / "ws-cloud",
        provider=cloud,
        usage_ledger=ledger,
    )
    result = cloud_agent.run("hello")
    assert result.finish_reason == "usage_cap"
    assert "Cloud usage cap reached" in result.text
    assert cloud.recorded_calls == []

    local_ledger = UsageLedger(
        home_dir=tmp_path / "home2", daily_usd_cap=0.01, pricing=PRICING
    )
    local_ledger.record(_event(input_tokens=100_000, output_tokens=100_000))
    local = RecordingProvider(name="ollama", responses=["local answer"])
    local_agent = build_agent(
        model="qwen2.5-coder:3b",
        workspace_path=tmp_path / "ws-local",
        provider=local,
        usage_ledger=local_ledger,
    )
    local_result = local_agent.run("hello")
    assert local_result.finish_reason == "done"
    assert len(local.recorded_calls) == 1


# -- agent recording ----------------------------------------------------------


def test_agent_records_provider_usage_without_estimator_flag(tmp_path: Path) -> None:
    ledger = _ledger(tmp_path)
    provider = FakeProvider(["hi there"], model_name="deepseek-flash", name="deepseek")
    agent = build_agent(
        model="deepseek-flash",
        workspace_path=tmp_path / "ws",
        provider=provider,
        usage_ledger=ledger,
    )
    agent._session_id = "sess-9"
    result = agent.run("say hi")
    assert result.finish_reason == "done"
    events = ledger.read_events()
    assert len(events) == 1
    event = events[0]
    assert event.estimated is False
    assert event.session == "sess-9"
    assert event.task_id.startswith("t-")
    assert event.provider == "deepseek"
    assert event.model == "deepseek-flash"
    assert event.local is False
    assert event.input_tokens == 10
    assert event.output_tokens == len("hi there")
    assert event.cost_usd == round(
        (10 * 0.30 + len("hi there") * 1.20) / 1_000_000, 6
    )


def test_agent_marks_estimated_when_provider_usage_is_missing(tmp_path: Path) -> None:
    ledger = _ledger(tmp_path)
    provider = FakeProvider(
        [
            ChatResponse(
                message=Message(role="assistant", content="estimated answer"),
                usage=None,
            )
        ]
    )
    agent = build_agent(
        model="fake-model",
        workspace_path=tmp_path / "ws",
        provider=provider,
        usage_ledger=ledger,
    )
    result = agent.run("hello")
    assert result.finish_reason == "done"
    event = ledger.read_events()[0]
    assert event.estimated is True
    assert event.input_tokens > 0
    assert event.output_tokens > 0
    assert event.local is True
    assert event.cost_usd == 0.0


def test_agent_local_calls_cost_zero_and_footer_is_set(tmp_path: Path) -> None:
    ledger = UsageLedger(home_dir=tmp_path / "home", pricing=PRICING)
    provider = FakeProvider(["ok"], name="ollama")
    agent = build_agent(
        model="qwen2.5-coder:3b",
        workspace_path=tmp_path / "ws",
        provider=provider,
        usage_ledger=ledger,
    )
    agent._session_id = "sess-local"
    agent.run("hello")
    event = ledger.read_events()[0]
    assert event.local is True
    assert event.cost_usd == 0.0
    footer = agent.usage_footer()
    assert footer is not None
    assert footer.text.startswith("local ")
    assert "cloud 0 tok" in footer.text
    assert footer.text.endswith("$0.000")


def test_agent_without_ledger_does_not_write_usage(tmp_path: Path) -> None:
    agent = build_agent(
        workspace_path=tmp_path / "ws", provider=FakeProvider(["ok"])
    )
    agent.run("hello")
    assert agent.record_usage(
        ChatResponse(message=Message(role="assistant", content="x")),
        prompt_messages=[Message(role="user", content="x")],
        tools=None,
        wall_ms=1,
    ) is None


# -- views, CSV, and reindex --------------------------------------------------


def _seed_events(ledger: UsageLedger) -> None:
    now = datetime.now(timezone.utc)
    for index in range(3):
        ledger.record(
            _event(
                ts=(now - timedelta(hours=index)).isoformat(),
                session="s1",
                input_tokens=1000 + index,
                output_tokens=100,
                wall_ms=1500,
            )
        )
    ledger.record(
        _event(
            ts=(now - timedelta(days=10)).isoformat(),
            input_tokens=50,
            output_tokens=5,
        )
    )


def test_handle_usage_command_today_and_week(tmp_path: Path) -> None:
    ledger = _ledger(tmp_path)
    _seed_events(ledger)
    agent = Agent.__new__(Agent)
    agent.usage_ledger = ledger

    today_out = io.StringIO()
    assert handle_usage_command(agent, "", output=today_out) is True
    today_text = today_out.getvalue()
    assert "Usage — today" in today_text
    assert "Last 7 days:" in today_text
    assert "By actor:" in today_text
    assert "By model:" in today_text

    week_out = io.StringIO()
    handle_usage_command(agent, "--week", output=week_out)
    week_text = week_out.getvalue()
    assert "Usage — rolling 7 days" in week_text
    assert "Last 7 days:" not in week_text
    # The 10-day-old event is outside the week window.
    assert "Calls: 3" in week_text


def test_usage_report_renders_empty_state(tmp_path: Path) -> None:
    ledger = _ledger(tmp_path)
    text = format_usage_report(ledger.report(days=1))
    assert "No model calls recorded." in text


def test_csv_export_has_header_and_counts_only(tmp_path: Path) -> None:
    ledger = _ledger(tmp_path)
    _seed_events(ledger)
    stream = io.StringIO()
    rows = ledger.export_csv(stream)
    assert rows == 4
    lines = stream.getvalue().strip().splitlines()
    assert lines[0].split(",") == list(CSV_HEADER)
    assert len(lines) == 5
    assert "prompt" not in stream.getvalue().lower()


def test_butter_usage_csv_cli(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    home = tmp_path / "butter-home"
    home.mkdir(parents=True, exist_ok=True)
    ledger = UsageLedger(home_dir=home, pricing=PRICING)
    _seed_events(ledger)
    assert main(["usage", "--csv"]) == 0
    out = capsys.readouterr().out
    assert out.splitlines()[0].split(",") == list(CSV_HEADER)
    assert main(["usage"]) == 0
    assert "Usage — today" in capsys.readouterr().out


def test_deleted_db_is_rebuilt_from_jsonl(tmp_path: Path) -> None:
    ledger = _ledger(tmp_path)
    _seed_events(ledger)
    before = ledger.report(days=7)
    ledger.db_path.unlink()
    fresh = UsageLedger(home_dir=tmp_path / "home", pricing=PRICING)
    after = fresh.report(days=7)
    assert after == before


def test_reindex_restores_usage_after_db_deletion(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    home = tmp_path / "butter-home"
    home.mkdir(parents=True, exist_ok=True)
    ledger = UsageLedger(home_dir=home, pricing=PRICING)
    _seed_events(ledger)
    before = ledger.report(days=7)
    ledger.db_path.unlink()
    workspace = tmp_path / "ws"
    workspace.mkdir()
    assert main(["--workspace", str(workspace), "reindex"]) == 0
    out = capsys.readouterr().out
    assert "Rebuilt usage index" in out
    restored = UsageLedger(home_dir=home, pricing=PRICING)
    assert restored.report(days=7) == before


def test_stale_db_is_rebuilt_after_new_event(tmp_path: Path) -> None:
    ledger = _ledger(tmp_path)
    ledger.record(_event(input_tokens=100))
    ledger.db_path.unlink()
    ledger.record(_event(input_tokens=200))
    report = ledger.report(days=7)
    assert report.calls == 2
    assert report.input_tokens == 300


# -- provider locality --------------------------------------------------------


def test_config_usage_and_pricing_sections(tmp_path: Path) -> None:
    workspace = tmp_path / "ws"
    (workspace / ".butter").mkdir(parents=True)
    (workspace / ".butter" / "config.toml").write_text(
        "\n".join(
            [
                "[usage]",
                "weekly_token_budget = 50000",
                "daily_usd_cap = 0.25",
                "",
                '[pricing."deepseek-flash"]',
                "input = 0.30",
                "cached_input = 0.006",
                "output = 1.20",
                'peak_hours = "08:00-20:00"',
            ]
        ),
        encoding="utf-8",
    )
    loaded = load_config(
        workspace_root=workspace,
        global_config_dir=tmp_path / "global",
        env={},
    )
    assert loaded.config.usage_weekly_token_budget == 50000
    assert loaded.config.usage_daily_usd_cap == 0.25
    assert loaded.config.pricing["deepseek-flash"]["input"] == 0.30
    ledger = UsageLedger(
        home_dir=tmp_path / "home",
        pricing=loaded.config.pricing,
        weekly_token_budget=loaded.config.usage_weekly_token_budget,
        daily_usd_cap=loaded.config.usage_daily_usd_cap,
    )
    priced = ledger.record(
        _event(
            ts="2026-04-01T12:00:00",
            input_tokens=1_000_000,
            output_tokens=0,
        )
    )
    assert priced.cost_usd == pytest.approx(0.30, abs=1e-9)


def test_provider_is_local_detection() -> None:
    class Stub:
        def __init__(self, name: str, base_url: str = "") -> None:
            self.name = name
            self.base_url = base_url

    assert provider_is_local(Stub("ollama")) is True
    assert provider_is_local(Stub("llama")) is True
    assert provider_is_local(Stub("fake")) is True
    assert provider_is_local(Stub("custom", "http://127.0.0.1:8080/v1")) is True
    assert provider_is_local(Stub("deepseek")) is False
    assert provider_is_local(Stub("custom", "https://api.example.com/v1")) is False


def test_usage_ledger_never_raises_on_unwritable_home(tmp_path: Path) -> None:
    blocker = tmp_path / "blocked"
    blocker.write_text("not a directory", encoding="utf-8")
    ledger = UsageLedger(home_dir=blocker)
    event = ledger.record(_event())
    assert event is not None
    assert ledger.last_error is not None
    assert ledger.report(days=1).calls == 0


def test_report_window_excludes_old_events_with_microsecond_timestamps(
    tmp_path: Path,
) -> None:
    ledger = _ledger(tmp_path)
    now = datetime.now(timezone.utc)
    ledger.record(_event(ts=(now - timedelta(days=8)).isoformat()))
    ledger.record(_event(ts=now.isoformat()))
    report = ledger.report(days=7)
    assert report.calls == 1


def test_default_usage_dir_uses_env_and_home(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from butter.usage import default_usage_dir

    assert default_usage_dir() == tmp_path / "butter-home"
    monkeypatch.delenv("BUTTER_HOME")
    assert default_usage_dir() == Path.home() / ".butter"


def test_parse_pricing_skips_invalid_rows() -> None:
    from butter.usage import parse_pricing

    parsed = parse_pricing(
        {"good": {"input": 1.0}, "bad": 5, "worse": {"input": "x"}, "ok": {}}
    )
    assert set(parsed) == {"good", "ok"}
    assert parsed["good"].input_per_mtok == 1.0


def test_bad_window_and_timestamp_are_treated_as_peak() -> None:
    assert in_peak_window("2026-04-01T12:00:00", "08:00") is True
    assert in_peak_window("2026-04-01T12:00:00", "aa:bb-cc:dd") is True
    assert in_peak_window("not-a-date", "08:00-20:00") is True
    assert in_peak_window("2026-04-01T12:00:00", "08:00-08:00") is True
    aware = datetime(2026, 4, 1, 12, 0, tzinfo=timezone.utc).isoformat()
    assert in_peak_window(aware, "00:00-24:00") is True


def test_from_record_rejects_bad_rows() -> None:
    assert UsageEvent.from_record("not-a-mapping") is None  # type: ignore[arg-type]
    assert UsageEvent.from_record({}) is None
    assert UsageEvent.from_record({"ts": "nope"}) is None


def test_local_event_with_cost_is_priced_to_zero(tmp_path: Path) -> None:
    ledger = _ledger(tmp_path)
    priced = ledger.price_event(_event(local=True, cost_usd=9.99))
    assert priced.cost_usd == 0.0
    kept = ledger.price_event(_event(model="unknown-model", cost_usd=2.5))
    assert kept.cost_usd == 2.5


def test_group_and_event_token_properties() -> None:
    from butter.usage import UsageGroup

    event = _event(input_tokens=7, output_tokens=3)
    assert event.tokens == 10
    cloud_only = UsageGroup("m", 1, 10, 5, 0, 0.0, 1000, 0, 15)
    assert cloud_only.tokens == 15
    assert cloud_only.tokens_per_second is None
    zero_wall = UsageGroup("m", 1, 10, 5, 0, 0.0, 0, 15, 0)
    assert zero_wall.tokens_per_second is None


def test_token_and_duration_formatting_branches() -> None:
    assert format_usage_footer(1_500_000, 123_000, 0.0).text.startswith(
        "local 1.50M tok · cloud 123k tok"
    )
    boundary = format_usage_footer(99_600, 999, 0.0).text
    assert "local 99.6k tok · cloud 999 tok" in boundary
    report = UsageReportStub(wall_ms=3_725_000, local_tokens=10, output_tokens=5)
    text = format_usage_report(report)
    assert "wall 1h 2m" in text
    minutes = UsageReportStub(wall_ms=125_000)
    assert "wall 2m 5s" in format_usage_report(minutes)


class UsageReportStub:
    """Minimal report-like object for formatter branch tests."""

    def __init__(
        self, *, wall_ms: int, local_tokens: int = 0, output_tokens: int = 0
    ) -> None:
        self.days = 1
        self.calls = 1
        self.input_tokens = 10
        self.output_tokens = output_tokens
        self.cached_tokens = 0
        self.cost_usd = 0.0
        self.wall_ms = wall_ms
        self.local_tokens = local_tokens
        self.cloud_tokens = 0
        self.by_actor = ()
        self.by_model = ()

    @property
    def has_data(self) -> bool:
        return True

    @property
    def tokens(self) -> int:
        return self.input_tokens + self.output_tokens

    @property
    def tokens_per_second(self) -> float | None:
        return None


def test_budget_status_text() -> None:
    from butter.usage import BudgetStatus

    empty = BudgetStatus(0, 0, 0.0, 0.0, 0.0, 0.0, "ok", ())
    assert "not configured" in format_budget_status(empty)
    configured = BudgetStatus(50, 100, 0.5, 0.1, 1.0, 0.1, "ok", ("week 50/100 tok (50%)",))
    assert format_budget_status(configured) == "Budgets: week 50/100 tok (50%)"


def test_default_window_with_naive_now_and_csv_cutoff(tmp_path: Path) -> None:
    ledger = _ledger(tmp_path)
    ledger.record(_event(ts="2026-04-01T12:00:00"))
    ledger.record(_event(ts="2026-03-01T12:00:00"))
    report = ledger.report(days=1, now=datetime(2026, 4, 1, 18, 0))
    assert report.calls == 1
    stream = io.StringIO()
    assert ledger.export_csv(stream, days=7) == 0
    assert ledger.cloud_allowed() is True


def test_broken_paths_are_recorded_not_raised(tmp_path: Path) -> None:
    home = tmp_path / "home"
    home.mkdir()
    (home / "usage.jsonl").mkdir()
    ledger = UsageLedger(home_dir=home)
    assert ledger.read_events() == []
    ledger.jsonl_path.rmdir()
    ledger.jsonl_path.write_text('{"ts": "bad"}\nnot json\n', encoding="utf-8")
    assert ledger.rebuild() == 0


def test_corrupt_db_is_reported_and_rebuilt(tmp_path: Path) -> None:
    ledger = _ledger(tmp_path)
    ledger.jsonl_path.parent.mkdir(parents=True, exist_ok=True)
    ledger.jsonl_path.write_text(
        json.dumps(_event(input_tokens=5).to_record()) + "\n", encoding="utf-8"
    )
    ledger.db_path.write_bytes(b"not a sqlite database")
    report = ledger.report(days=7)
    assert ledger.last_error is not None
    assert report.calls == 0
    assert ledger.rebuild() == 1


def test_record_reports_db_failure(tmp_path: Path) -> None:
    ledger = _ledger(tmp_path)
    ledger.db_path.parent.mkdir(parents=True, exist_ok=True)
    ledger.db_path.write_bytes(b"not a sqlite database")
    ledger.record(_event())
    assert ledger.last_error is not None
    assert len(ledger.read_events()) == 1


def test_usage_recording_is_fast_for_many_events(tmp_path: Path) -> None:
    ledger = _ledger(tmp_path)
    now = datetime.now(timezone.utc)
    for index in range(200):
        ledger.record(
            _event(
                ts=(now - timedelta(minutes=index)).isoformat(),
                input_tokens=10,
                output_tokens=5,
            )
        )
    started = time.perf_counter()
    report = ledger.report(days=7)
    elapsed = time.perf_counter() - started
    assert report.calls == 200
    assert elapsed < 0.2
