"""Usage ledger: per-call token and cost record (Session 7.18).

Truth is the append-only JSONL file `<home>/usage.jsonl`. The SQLite file
`<home>/usage.db` is a derived, rebuildable index. Deleting the database and
running `butter reindex` (or any read) restores the same numbers.

Events store counts and model names only: never prompts, file paths, or
messages. Local calls always cost 0. Cloud costs come from the config table
`[pricing.<model>]`; the code ships no cloud prices.
"""

from __future__ import annotations

import csv
import json
import os
import sqlite3
from collections.abc import Mapping
from contextlib import closing
from dataclasses import dataclass, replace
from datetime import datetime, time, timedelta, timezone
from pathlib import Path
from typing import Any, TextIO
from urllib.parse import urlparse

USAGE_JSONL_NAME = "usage.jsonl"
USAGE_DB_NAME = "usage.db"
LOCAL_PROVIDERS = frozenset({"ollama", "llama", "fake"})
LOCAL_HOSTS = frozenset({"localhost", "127.0.0.1", "::1"})
WARN_RATIO = 0.80

USAGE_SCHEMA: tuple[str, ...] = (
    "CREATE TABLE IF NOT EXISTS usage("
    "id INTEGER PRIMARY KEY, ts TEXT, session TEXT, task_id TEXT, unit_id TEXT, "
    "actor TEXT, provider TEXT, model TEXT, input_tokens INTEGER, "
    "output_tokens INTEGER, cached_tokens INTEGER, wall_ms INTEGER, local INTEGER, "
    "cost_usd REAL, estimated INTEGER, stage TEXT DEFAULT '', "
    "peak INTEGER DEFAULT 0, template_version TEXT DEFAULT '')",
    "CREATE INDEX IF NOT EXISTS usage_ts ON usage(ts)",
    "CREATE INDEX IF NOT EXISTS usage_session ON usage(session, ts)",
    "CREATE TABLE IF NOT EXISTS meta(key TEXT PRIMARY KEY, value TEXT)",
)

_INSERT_COLUMNS = (
    "ts",
    "session",
    "task_id",
    "unit_id",
    "actor",
    "provider",
    "model",
    "input_tokens",
    "output_tokens",
    "cached_tokens",
    "wall_ms",
    "local",
    "cost_usd",
    "estimated",
    "stage",
    "peak",
    "template_version",
)

CSV_HEADER: tuple[str, ...] = (
    "ts",
    "session",
    "task_id",
    "unit_id",
    "actor",
    "provider",
    "model",
    "input_tokens",
    "output_tokens",
    "cached_tokens",
    "wall_ms",
    "local",
    "cost_usd",
    "estimated",
    "stage",
    "peak",
    "template_version",
)


def default_usage_dir() -> Path:
    """Return the Butter home directory for usage files.

    `BUTTER_HOME` overrides `~/.butter` so tests and portable installs never
    write the real home directory.
    """
    override = os.environ.get("BUTTER_HOME", "").strip()
    if override:
        return Path(override).expanduser()
    return Path.home() / ".butter"


def provider_is_local(provider: Any) -> bool:
    """Return True when a provider is local (no cloud bill)."""
    flag = getattr(provider, "local", None)
    if isinstance(flag, bool):
        return flag
    name = str(getattr(provider, "name", "") or "").strip().lower()
    if name in LOCAL_PROVIDERS:
        return True
    base_url = str(getattr(provider, "base_url", "") or "").strip()
    if not base_url:
        return False
    host = urlparse(base_url).hostname
    return (host or "").lower() in LOCAL_HOSTS


# -- pricing ------------------------------------------------------------------


@dataclass(frozen=True)
class Pricing:
    """USD per million tokens for one model, with an optional peak window."""

    input_per_mtok: float = 0.0
    cached_input_per_mtok: float = 0.0
    output_per_mtok: float = 0.0
    peak_hours: str = ""
    off_peak_factor: float = 0.5

    @classmethod
    def from_mapping(cls, data: Mapping[str, Any]) -> Pricing:
        """Build a Pricing entry from a `[pricing.<model>]` table."""
        return cls(
            input_per_mtok=max(0.0, float(data.get("input", 0.0) or 0.0)),
            cached_input_per_mtok=max(
                0.0, float(data.get("cached_input", 0.0) or 0.0)
            ),
            output_per_mtok=max(0.0, float(data.get("output", 0.0) or 0.0)),
            peak_hours=str(data.get("peak_hours", "") or "").strip(),
            off_peak_factor=max(0.0, float(data.get("off_peak_factor", 0.5) or 0.0)),
        )


def parse_pricing(raw: Mapping[str, Any] | None) -> dict[str, Pricing]:
    """Parse the `pricing` config table into Pricing entries (invalid rows skipped)."""
    result: dict[str, Pricing] = {}
    if not isinstance(raw, Mapping):
        return result
    for model, entry in raw.items():
        if not isinstance(entry, Mapping):
            continue
        try:
            result[str(model)] = Pricing.from_mapping(entry)
        except (TypeError, ValueError):
            continue
    return result


def _parse_timestamp(ts: str) -> datetime | None:
    try:
        return datetime.fromisoformat(ts)
    except (TypeError, ValueError):
        return None


def _parse_window(spec: str) -> tuple[int, int] | None:
    """Parse `HH:MM-HH:MM` into minutes of day; None when invalid or empty."""
    text = (spec or "").strip()
    if not text or "-" not in text:
        return None
    start_raw, _, end_raw = text.partition("-")
    try:
        start_h, start_m = (int(part) for part in start_raw.strip().split(":"))
        end_h, end_m = (int(part) for part in end_raw.strip().split(":"))
    except ValueError:
        return None
    if not (0 <= start_h <= 23 and 0 <= end_h <= 24):
        return None
    if not (0 <= start_m <= 59 and 0 <= end_m <= 59):
        return None
    return start_h * 60 + start_m, (end_h * 60 + end_m) % (24 * 60)


def in_peak_window(ts: str, peak_hours: str) -> bool:
    """Return True when `ts` falls inside `peak_hours` (local time).

    An empty or invalid window means "all hours are peak".
    """
    window = _parse_window(peak_hours)
    moment = _parse_timestamp(ts)
    if window is None or moment is None:
        return True
    if moment.tzinfo is not None:
        moment = moment.astimezone()
    minutes = moment.hour * 60 + moment.minute
    start, end = window
    if start == end:
        return True
    if start < end:
        return start <= minutes < end
    return minutes >= start or minutes < end


def estimate_cost(
    pricing: Pricing | None,
    *,
    input_tokens: int,
    cached_tokens: int,
    output_tokens: int,
    ts: str,
    local: bool,
) -> float:
    """Return the call cost in USD, rounded to 6 decimals."""
    if local or pricing is None:
        return 0.0
    cached = max(0, min(int(cached_tokens), int(input_tokens)))
    fresh = max(0, int(input_tokens) - cached)
    multiplier = (
        1.0 if in_peak_window(ts, pricing.peak_hours) else pricing.off_peak_factor
    )
    cost = (
        fresh * pricing.input_per_mtok
        + cached * pricing.cached_input_per_mtok
        + max(0, int(output_tokens)) * pricing.output_per_mtok
    ) / 1_000_000.0
    return round(cost * multiplier, 6)


# -- events -------------------------------------------------------------------


@dataclass(frozen=True)
class UsageEvent:
    """One model call: counts, model name, wall time, and cost."""

    ts: str
    session: str
    task_id: str
    unit_id: str | None
    actor: str
    provider: str
    model: str
    input_tokens: int
    output_tokens: int
    cached_tokens: int
    wall_ms: int
    local: bool
    cost_usd: float
    estimated: bool
    stage: str = ""
    peak: bool = False
    template_version: str = ""

    def __post_init__(self) -> None:
        moment = _parse_timestamp(self.ts)
        if moment is not None and moment.tzinfo is not None:
            normalized = moment.astimezone(timezone.utc).isoformat()
            object.__setattr__(self, "ts", normalized)

    @property
    def tokens(self) -> int:
        """Return input plus output tokens."""
        return int(self.input_tokens) + int(self.output_tokens)

    def to_record(self) -> dict[str, Any]:
        """Return the JSONL record (counts only, no prompts or paths)."""
        return {
            "ts": self.ts,
            "session": self.session,
            "task_id": self.task_id,
            "unit_id": self.unit_id,
            "actor": self.actor,
            "provider": self.provider,
            "model": self.model,
            "input_tokens": int(self.input_tokens),
            "output_tokens": int(self.output_tokens),
            "cached_tokens": int(self.cached_tokens),
            "wall_ms": int(self.wall_ms),
            "local": bool(self.local),
            "cost_usd": float(self.cost_usd),
            "estimated": bool(self.estimated),
            "stage": self.stage,
            "peak": bool(self.peak),
            "template_version": self.template_version,
        }

    @classmethod
    def from_record(cls, record: Mapping[str, Any]) -> UsageEvent | None:
        """Parse one JSONL record; return None when it is unusable."""
        if not isinstance(record, Mapping):
            return None
        ts = str(record.get("ts") or "").strip()
        if not ts or _parse_timestamp(ts) is None:
            return None
        unit = record.get("unit_id")
        return cls(
            ts=ts,
            session=str(record.get("session") or ""),
            task_id=str(record.get("task_id") or ""),
            unit_id=None if unit is None else str(unit),
            actor=str(record.get("actor") or "worker"),
            provider=str(record.get("provider") or ""),
            model=str(record.get("model") or ""),
            input_tokens=max(0, int(record.get("input_tokens", 0) or 0)),
            output_tokens=max(0, int(record.get("output_tokens", 0) or 0)),
            cached_tokens=max(0, int(record.get("cached_tokens", 0) or 0)),
            wall_ms=max(0, int(record.get("wall_ms", 0) or 0)),
            local=bool(record.get("local", False)),
            cost_usd=max(0.0, float(record.get("cost_usd", 0.0) or 0.0)),
            estimated=bool(record.get("estimated", False)),
            stage=str(record.get("stage") or ""),
            peak=bool(record.get("peak", False)),
            template_version=str(record.get("template_version") or ""),
        )


# -- reports ------------------------------------------------------------------


@dataclass(frozen=True)
class UsageGroup:
    """One row of the /usage table, grouped by actor or model."""

    key: str
    calls: int
    input_tokens: int
    output_tokens: int
    cached_tokens: int
    cost_usd: float
    wall_ms: int
    local_tokens: int
    cloud_tokens: int

    @property
    def tokens(self) -> int:
        """Return input plus output tokens."""
        return self.input_tokens + self.output_tokens

    @property
    def tokens_per_second(self) -> float | None:
        """Return output tokens per second for local calls, else None."""
        if self.local_tokens <= 0 or self.wall_ms <= 0:
            return None
        return self.output_tokens / (self.wall_ms / 1000.0)


@dataclass(frozen=True)
class UsageReport:
    """Aggregated usage for one window."""

    days: int
    calls: int
    input_tokens: int
    output_tokens: int
    cached_tokens: int
    cost_usd: float
    wall_ms: int
    local_tokens: int
    cloud_tokens: int
    by_actor: tuple[UsageGroup, ...]
    by_model: tuple[UsageGroup, ...]

    @property
    def tokens(self) -> int:
        """Return input plus output tokens."""
        return self.input_tokens + self.output_tokens

    @property
    def has_data(self) -> bool:
        """True when the window holds at least one call."""
        return self.calls > 0

    @property
    def tokens_per_second(self) -> float | None:
        """Return output tokens per second for local calls, else None."""
        if self.local_tokens <= 0 or self.wall_ms <= 0:
            return None
        return self.output_tokens / (self.wall_ms / 1000.0)


@dataclass(frozen=True)
class BudgetStatus:
    """Weekly token and daily USD budget state."""

    weekly_tokens: int
    weekly_budget: int
    weekly_ratio: float
    daily_cost: float
    daily_cap: float
    daily_ratio: float
    level: str  # "ok" | "warn" | "cap"
    reasons: tuple[str, ...]

    @property
    def capped(self) -> bool:
        """True when a configured budget is fully used."""
        return self.level == "cap"


@dataclass(frozen=True)
class UsageFooter:
    """Short usage line shown after a task."""

    text: str
    level: str  # "ok" | "warn" | "cap"


def _fmt_tokens(count: int) -> str:
    value = int(count)
    if value >= 1_000_000:
        return f"{value / 1_000_000:.2f}M"
    if value >= 1_000:
        rounded = value / 1_000
        if rounded >= 100:
            return f"{rounded:.0f}k"
        return f"{rounded:.1f}".rstrip("0").rstrip(".") + "k"
    return str(value)


def _fmt_duration(ms: int) -> str:
    seconds = int(ms) // 1000
    if seconds < 60:
        return f"{seconds}s"
    minutes, seconds = divmod(seconds, 60)
    if minutes < 60:
        return f"{minutes}m {seconds}s"
    hours, minutes = divmod(minutes, 60)
    return f"{hours}h {minutes}m"


def _fmt_cost(cost: float) -> str:
    return f"${cost:.4f}"


def format_usage_footer(
    local_tokens: int, cloud_tokens: int, cost_usd: float, level: str = "ok"
) -> UsageFooter:
    """Build the footer line `local 18k tok · cloud 9k tok · $0.008`."""
    text = (
        f"local {_fmt_tokens(local_tokens)} tok · "
        f"cloud {_fmt_tokens(cloud_tokens)} tok · ${cost_usd:.3f}"
    )
    return UsageFooter(text=text, level=level)


def format_usage_report(report: UsageReport, *, title: str | None = None) -> str:
    """Render one UsageReport as text."""
    header = title or f"Usage — last {report.days} day(s)"
    if not report.has_data:
        return f"{header}\n  No model calls recorded."
    rate = report.tokens_per_second
    rate_text = f" | {rate:.1f} tok/s (local)" if rate is not None else ""
    lines = [
        header,
        (
            f"  Calls: {report.calls} | input {report.input_tokens:,} tok | "
            f"output {report.output_tokens:,} tok | cached {report.cached_tokens:,} tok | "
            f"{_fmt_cost(report.cost_usd)} | wall {_fmt_duration(report.wall_ms)}"
            f"{rate_text}"
        ),
        (
            f"  Local: {report.local_tokens:,} tok | "
            f"Cloud: {report.cloud_tokens:,} tok"
        ),
        "  By actor:",
    ]
    for group in report.by_actor:
        lines.append(
            f"    {group.key:<10} calls {group.calls:>4}  "
            f"in {group.input_tokens:>9,}  out {group.output_tokens:>7,}  "
            f"cached {group.cached_tokens:>7,}  {_fmt_cost(group.cost_usd)}"
        )
    lines.append("  By model:")
    for group in report.by_model:
        scope = "local" if group.local_tokens >= group.cloud_tokens else "cloud"
        lines.append(
            f"    {group.key:<28} calls {group.calls:>4}  "
            f"in {group.input_tokens:>9,}  out {group.output_tokens:>7,}  "
            f"cached {group.cached_tokens:>7,}  {_fmt_cost(group.cost_usd)}  {scope}"
        )
    return "\n".join(lines)


def format_budget_status(status: BudgetStatus) -> str:
    """Render the configured budget state in one line."""
    if not status.reasons:
        return "Budgets: not configured (set usage.weekly_token_budget or usage.daily_usd_cap)."
    return "Budgets: " + "; ".join(status.reasons)


class UsageLedger:
    """Append usage events to JSONL and query the derived SQLite index."""

    def __init__(
        self,
        home_dir: str | Path | None = None,
        *,
        jsonl_path: str | Path | None = None,
        db_path: str | Path | None = None,
        pricing: Mapping[str, Any] | None = None,
        weekly_token_budget: int = 0,
        daily_usd_cap: float = 0.0,
    ) -> None:
        base = Path(home_dir) if home_dir is not None else default_usage_dir()
        self.jsonl_path = Path(jsonl_path) if jsonl_path else base / USAGE_JSONL_NAME
        self.db_path = Path(db_path) if db_path else base / USAGE_DB_NAME
        self.pricing = parse_pricing(pricing)
        self.weekly_token_budget = max(0, int(weekly_token_budget or 0))
        self.daily_usd_cap = max(0.0, float(daily_usd_cap or 0.0))
        self.last_error: str | None = None
        self._session_totals: dict[str, list[float]] = {}
        self._budget_cache: BudgetStatus | None = None
        self._budget_stamp = 0
        self._change_stamp = 0

    # -- writing --------------------------------------------------------------

    def _connect(self) -> sqlite3.Connection:
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(str(self.db_path))
        try:
            for statement in USAGE_SCHEMA:
                conn.execute(statement)
            cols = {
                str(row[1])
                for row in conn.execute("PRAGMA table_info(usage)").fetchall()
            }
            if "stage" not in cols:
                conn.execute("ALTER TABLE usage ADD COLUMN stage TEXT DEFAULT ''")
            if "peak" not in cols:
                conn.execute("ALTER TABLE usage ADD COLUMN peak INTEGER DEFAULT 0")
            if "template_version" not in cols:
                conn.execute(
                    "ALTER TABLE usage ADD COLUMN template_version TEXT DEFAULT ''"
                )
        except BaseException:
            conn.close()
            raise
        return conn

    def _jsonl_signature(self) -> str:
        try:
            stat = self.jsonl_path.stat()
        except OSError:
            return "0:0"
        return f"{stat.st_size}:{stat.st_mtime_ns}"

    def _stored_signature(self, conn: sqlite3.Connection) -> str | None:
        try:
            row = conn.execute(
                "SELECT value FROM meta WHERE key = 'jsonl'"
            ).fetchone()
        except sqlite3.Error:
            return None
        return None if row is None else str(row[0])

    def _set_signature(self, conn: sqlite3.Connection) -> None:
        conn.execute(
            "INSERT OR REPLACE INTO meta(key, value) VALUES ('jsonl', ?)",
            (self._jsonl_signature(),),
        )

    def price_event(self, event: UsageEvent) -> UsageEvent:
        """Return the event with `cost_usd` computed from configured pricing."""
        pricing = self.pricing.get(event.model)
        if event.local:
            cost = 0.0
        elif pricing is not None:
            cost = estimate_cost(
                pricing,
                input_tokens=event.input_tokens,
                cached_tokens=event.cached_tokens,
                output_tokens=event.output_tokens,
                ts=event.ts,
                local=False,
            )
        else:
            cost = max(0.0, event.cost_usd)
        if cost == event.cost_usd:
            return event
        return replace(event, cost_usd=cost)

    def record(self, event: UsageEvent) -> UsageEvent:
        """Append one priced event to the JSONL truth and to the index."""
        priced = self.price_event(event)
        before = self._jsonl_signature()
        try:
            self.jsonl_path.parent.mkdir(parents=True, exist_ok=True)
            with self.jsonl_path.open("a", encoding="utf-8") as handle:
                handle.write(json.dumps(priced.to_record(), ensure_ascii=False) + "\n")
        except OSError as exc:
            self.last_error = f"{type(exc).__name__}: {exc}"
            return priced
        self._add_session_total(priced)
        self._change_stamp += 1

        try:
            if not self.db_path.is_file():
                self.rebuild()
                return priced
            with closing(self._connect()) as conn, conn:
                if self._stored_signature(conn) != before:
                    # Index is stale: rebuild from the full truth file instead.
                    pass
                else:
                    conn.execute(
                        f"INSERT INTO usage({', '.join(_INSERT_COLUMNS)}) "
                        f"VALUES ({', '.join('?' for _ in _INSERT_COLUMNS)})",
                        self._row(priced),
                    )
                    self._set_signature(conn)
                    return priced
            self.rebuild()
        except (sqlite3.Error, OSError) as exc:
            self.last_error = f"{type(exc).__name__}: {exc}"
            try:
                self.rebuild()
            except OSError:
                pass
        return priced

    def _row(self, event: UsageEvent) -> tuple[Any, ...]:
        return (
            event.ts,
            event.session,
            event.task_id,
            event.unit_id,
            event.actor,
            event.provider,
            event.model,
            int(event.input_tokens),
            int(event.output_tokens),
            int(event.cached_tokens),
            int(event.wall_ms),
            1 if event.local else 0,
            float(event.cost_usd),
            1 if event.estimated else 0,
            event.stage,
            1 if event.peak else 0,
            event.template_version,
        )

    def _add_session_total(self, event: UsageEvent) -> None:
        totals = self._session_totals.setdefault(event.session, [0.0, 0.0, 0.0])
        if event.local:
            totals[0] += event.tokens
        else:
            totals[1] += event.tokens
        totals[2] += event.cost_usd

    # -- rebuilding -----------------------------------------------------------

    def read_events(self) -> list[UsageEvent]:
        """Read every usage event from the JSONL truth file, oldest first."""
        events: list[UsageEvent] = []
        try:
            data = self.jsonl_path.read_bytes()
        except OSError:
            return events
        for raw in data.split(b"\n"):
            if not raw.strip():
                continue
            try:
                record = json.loads(raw.decode("utf-8", errors="replace"))
            except json.JSONDecodeError:
                continue
            event = UsageEvent.from_record(record)
            if event is not None:
                events.append(event)
        return events

    def rebuild(self) -> int:
        """Replace the index with a fresh read of the JSONL file."""
        events = self.read_events()
        try:
            with closing(self._connect()) as conn, conn:
                conn.execute("DELETE FROM usage")
                conn.executemany(
                    f"INSERT INTO usage({', '.join(_INSERT_COLUMNS)}) "
                    f"VALUES ({', '.join('?' for _ in _INSERT_COLUMNS)})",
                    [self._row(event) for event in events],
                )
                self._set_signature(conn)
            self._session_totals.clear()
            for event in events:
                self._add_session_total(event)
            self._change_stamp += 1
        except (sqlite3.Error, OSError) as exc:
            self.last_error = f"{type(exc).__name__}: {exc}"
        return len(events)

    def _ensure_current(self) -> None:
        """Rebuild the index when the truth file changed or the DB is missing."""
        if not self.jsonl_path.is_file():
            return
        try:
            if not self.db_path.is_file():
                self.rebuild()
                return
            with closing(self._connect()) as conn:
                stored = self._stored_signature(conn)
            if stored != self._jsonl_signature():
                self.rebuild()
        except (sqlite3.Error, OSError) as exc:
            self.last_error = f"{type(exc).__name__}: {exc}"

    # -- queries --------------------------------------------------------------

    def _rows_since(self, start_iso: str) -> list[tuple[Any, ...]]:
        try:
            with closing(self._connect()) as conn:
                return list(
                    conn.execute(
                        "SELECT actor, model, local, COUNT(*), "
                        "COALESCE(SUM(input_tokens), 0), "
                        "COALESCE(SUM(output_tokens), 0), "
                        "COALESCE(SUM(cached_tokens), 0), "
                        "COALESCE(SUM(wall_ms), 0), "
                        "COALESCE(SUM(cost_usd), 0) "
                        "FROM usage WHERE ts >= ? GROUP BY actor, model, local",
                        (start_iso,),
                    ).fetchall()
                )
        except (sqlite3.Error, OSError) as exc:
            self.last_error = f"{type(exc).__name__}: {exc}"
            return []

    def _window_start(self, days: int, now: datetime | None = None) -> datetime:
        moment = now or datetime.now(timezone.utc)
        if moment.tzinfo is None:
            moment = moment.replace(tzinfo=timezone.utc)
        local_now = moment.astimezone()
        if days <= 1:
            start_local = datetime.combine(
                local_now.date(), time(0, 0), tzinfo=local_now.tzinfo
            )
            return start_local.astimezone(timezone.utc)
        return moment - timedelta(days=days)

    def query_events(
        self, days: int | None = None, now: datetime | None = None
    ) -> list[UsageEvent]:
        """Return stored usage events from the index, optionally bounded by days."""
        self._ensure_current()
        if not self.db_path.is_file():
            return []
        cols = ", ".join(_INSERT_COLUMNS)
        try:
            with closing(self._connect()) as conn:
                if days is None:
                    rows = conn.execute(
                        f"SELECT {cols} FROM usage ORDER BY ts ASC, id ASC"
                    ).fetchall()
                else:
                    start = self._window_start(max(1, int(days)), now)
                    rows = conn.execute(
                        f"SELECT {cols} FROM usage WHERE ts >= ? ORDER BY ts ASC, id ASC",
                        (start.isoformat(),),
                    ).fetchall()
        except (sqlite3.Error, OSError) as exc:
            self.last_error = f"{type(exc).__name__}: {exc}"
            return []
        events: list[UsageEvent] = []
        for row in rows:
            events.append(
                UsageEvent(
                    ts=str(row[0]),
                    session=str(row[1]),
                    task_id=str(row[2]),
                    unit_id=None if row[3] is None else str(row[3]),
                    actor=str(row[4]),
                    provider=str(row[5]),
                    model=str(row[6]),
                    input_tokens=int(row[7]),
                    output_tokens=int(row[8]),
                    cached_tokens=int(row[9]),
                    wall_ms=int(row[10]),
                    local=bool(row[11]),
                    cost_usd=float(row[12]),
                    estimated=bool(row[13]),
                    stage=str(row[14] or ""),
                    peak=bool(row[15]),
                    template_version=str(row[16] or ""),
                )
            )
        return events

    def report(self, days: int = 1, now: datetime | None = None) -> UsageReport:
        """Aggregate today (`days=1`) or a rolling window by actor and model."""
        self._ensure_current()
        window = max(1, int(days))
        start = self._window_start(window, now)
        rows = self._rows_since(start.isoformat())

        actor_rows: dict[str, dict[str, Any]] = {}
        model_rows: dict[str, dict[str, Any]] = {}
        # calls, input, output, cached, cost, wall, local tokens, cloud tokens
        totals: list[Any] = [0, 0, 0, 0, 0.0, 0, 0, 0]
        for actor, model, local, calls, tok_in, tok_out, cached, wall, cost in rows:
            local_flag = bool(local)
            tokens = int(tok_in) + int(tok_out)
            for bucket, key in ((actor_rows, str(actor)), (model_rows, str(model))):
                entry = bucket.setdefault(
                    key,
                    {
                        "calls": 0,
                        "in": 0,
                        "out": 0,
                        "cached": 0,
                        "cost": 0.0,
                        "wall": 0,
                        "local": 0,
                        "cloud": 0,
                    },
                )
                entry["calls"] += int(calls)
                entry["in"] += int(tok_in)
                entry["out"] += int(tok_out)
                entry["cached"] += int(cached)
                entry["cost"] += float(cost)
                entry["wall"] += int(wall)
                entry["local" if local_flag else "cloud"] += tokens
            totals[0] += int(calls)
            totals[1] += int(tok_in)
            totals[2] += int(tok_out)
            totals[3] += int(cached)
            totals[4] += float(cost)
            totals[5] += int(wall)
            totals[6 if local_flag else 7] += tokens

        def _groups(bucket: dict[str, dict[str, Any]]) -> tuple[UsageGroup, ...]:
            ordered = sorted(
                bucket.items(),
                key=lambda item: (item[1]["in"] + item[1]["out"]),
                reverse=True,
            )
            return tuple(
                UsageGroup(
                    key=key,
                    calls=int(entry["calls"]),
                    input_tokens=int(entry["in"]),
                    output_tokens=int(entry["out"]),
                    cached_tokens=int(entry["cached"]),
                    cost_usd=float(entry["cost"]),
                    wall_ms=int(entry["wall"]),
                    local_tokens=int(entry["local"]),
                    cloud_tokens=int(entry["cloud"]),
                )
                for key, entry in ordered
            )

        return UsageReport(
            days=window,
            calls=totals[0],
            input_tokens=totals[1],
            output_tokens=totals[2],
            cached_tokens=totals[3],
            cost_usd=totals[4],
            wall_ms=totals[5],
            local_tokens=totals[6],
            cloud_tokens=totals[7],
            by_actor=_groups(actor_rows),
            by_model=_groups(model_rows),
        )

    def budget(self, now: datetime | None = None) -> BudgetStatus:
        """Return the weekly token and daily USD budget state."""
        if (
            now is None
            and self._budget_cache is not None
            and self._budget_stamp == self._change_stamp
        ):
            return self._budget_cache
        weekly = self.report(days=7, now=now)
        daily = self.report(days=1, now=now)
        weekly_ratio = (
            weekly.tokens / self.weekly_token_budget
            if self.weekly_token_budget > 0
            else 0.0
        )
        daily_ratio = (
            daily.cost_usd / self.daily_usd_cap if self.daily_usd_cap > 0 else 0.0
        )
        reasons: list[str] = []
        if self.weekly_token_budget > 0:
            reasons.append(
                f"week {weekly.tokens:,}/{self.weekly_token_budget:,} tok "
                f"({weekly_ratio * 100:.0f}%)"
            )
        if self.daily_usd_cap > 0:
            reasons.append(
                f"today {_fmt_cost(daily.cost_usd)}/${self.daily_usd_cap:.2f} "
                f"({daily_ratio * 100:.0f}%)"
            )
        ratio = max(weekly_ratio, daily_ratio)
        if ratio >= 1.0:
            level = "cap"
        elif ratio >= WARN_RATIO:
            level = "warn"
        else:
            level = "ok"
        status = BudgetStatus(
            weekly_tokens=weekly.tokens,
            weekly_budget=self.weekly_token_budget,
            weekly_ratio=weekly_ratio,
            daily_cost=daily.cost_usd,
            daily_cap=self.daily_usd_cap,
            daily_ratio=daily_ratio,
            level=level,
            reasons=tuple(reasons),
        )
        if now is None:
            self._budget_cache = status
            self._budget_stamp = self._change_stamp
        return status

    def cloud_allowed(self, now: datetime | None = None) -> bool:
        """Return False when a configured budget is at 100%."""
        return not self.budget(now=now).capped

    def session_footer(self, session: str) -> UsageFooter:
        """Return the short per-task footer built from this process's calls."""
        totals = self._session_totals.get(session, [0.0, 0.0, 0.0])
        level = self.budget().level
        return format_usage_footer(int(totals[0]), int(totals[1]), totals[2], level)

    def export_csv(self, stream: TextIO, days: int | None = None) -> int:
        """Write the JSONL truth as CSV and return the number of rows written."""
        cutoff = self._window_start(days).isoformat() if days else None
        written = 0
        writer = csv.writer(stream)
        writer.writerow(CSV_HEADER)
        for event in self.read_events():
            if cutoff is not None and event.ts < cutoff:
                continue
            record = event.to_record()
            writer.writerow([record[key] for key in CSV_HEADER])
            written += 1
        return written
