"""Failure ledger: queryable copy of audit failure events (Session 7.15).

Truth is the audit JSONL under `.butter/log/<session>.jsonl` (`type=failure`).
The `failures` table in `.butter/index.db` is derived and rebuildable. A
rebuild reads every log file in order, so `butter reindex` restores the same
counts after the database is deleted.

The ledger never raises into a task: a broken database is reported through
`last_error` and rebuilt by the next reindex or doctor run.
"""

from __future__ import annotations

import json
import sqlite3
from contextlib import closing
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Iterable

from butter.health.taxonomy import DECISION_CLASSES, NEXT_ACTIONS, FailureEvent

FAILURES_SCHEMA: tuple[str, ...] = (
    "CREATE TABLE IF NOT EXISTS failures("
    "id INTEGER PRIMARY KEY, ts TEXT, session TEXT, task_id TEXT, turn INTEGER, "
    "tool TEXT, error_class TEXT, path TEXT, model TEXT, provider TEXT, "
    "attempt INTEGER, ladder_step TEXT, recovered INTEGER, kind TEXT)",
    "CREATE INDEX IF NOT EXISTS failures_class ON failures(error_class, ts)",
)

_FAILURE_COLUMNS = (
    "ts",
    "session",
    "task_id",
    "turn",
    "tool",
    "error_class",
    "path",
    "model",
    "provider",
    "attempt",
    "ladder_step",
    "recovered",
    "kind",
)


@dataclass(frozen=True)
class FailureSummary:
    """One row of the doctor failure insight."""

    error_class: str
    count: int
    tools: tuple[str, ...]
    models: tuple[str, ...]

    @property
    def action(self) -> str:
        """Return the static recommended action for this class."""
        return NEXT_ACTIONS.get(self.error_class, NEXT_ACTIONS["UNKNOWN"])


def ensure_failures_schema(conn: sqlite3.Connection) -> None:
    """Create the derived `failures` table and index on a connection."""
    for statement in FAILURES_SCHEMA:
        conn.execute(statement)


class FailureLedger:
    """Append failure rows to `.butter/index.db` and rebuild them from JSONL."""

    def __init__(
        self,
        workspace_root: str | Path,
        db_path: Path | None = None,
        log_dir: Path | None = None,
        session: str = "",
    ) -> None:
        self.workspace_root = Path(workspace_root)
        self.db_path = db_path or (self.workspace_root / ".butter" / "index.db")
        self.log_dir = log_dir or (self.workspace_root / ".butter" / "log")
        self.session = session
        self.last_error: str | None = None

    # -- writing --------------------------------------------------------------

    def record(self, event: FailureEvent) -> int | None:
        """Insert one row and return its id, or None when the DB is unusable."""
        try:
            with closing(self._connect()) as conn, conn:
                cursor = conn.execute(
                    f"INSERT INTO failures({', '.join(_FAILURE_COLUMNS)}) "
                    f"VALUES ({', '.join('?' for _ in _FAILURE_COLUMNS)})",
                    (
                        event.ts,
                        event.session,
                        event.task_id,
                        event.turn,
                        event.tool,
                        event.error_class,
                        event.path,
                        event.model,
                        event.provider,
                        event.attempt,
                        event.ladder_step,
                        1 if event.recovered else 0,
                        event.kind,
                    ),
                )
                return int(cursor.lastrowid or 0)
        except sqlite3.Error as exc:
            self.last_error = f"{type(exc).__name__}: {exc}"
            return None

    def mark_recovered(self, row_id: int | None) -> None:
        """Set `recovered=1` on one row when the next same call succeeds."""
        if not row_id:
            return
        try:
            with closing(self._connect()) as conn, conn:
                conn.execute("UPDATE failures SET recovered = 1 WHERE id = ?", (row_id,))
        except sqlite3.Error as exc:
            self.last_error = f"{type(exc).__name__}: {exc}"

    # -- rebuilding -----------------------------------------------------------

    def _connect(self) -> sqlite3.Connection:
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(str(self.db_path))
        try:
            ensure_failures_schema(conn)
        except BaseException:
            conn.close()
            raise
        return conn

    def read_events(self) -> list[FailureEvent]:
        """Read every failure event from the audit JSONL files, oldest first."""
        events: list[FailureEvent] = []
        if not self.log_dir.is_dir():
            return events
        for path in sorted(self.log_dir.glob("*.jsonl")):
            try:
                data = path.read_bytes()
            except OSError:
                continue
            for raw in data.split(b"\n"):
                if not raw.strip():
                    continue
                try:
                    record = json.loads(raw.decode("utf-8", errors="replace"))
                except json.JSONDecodeError:
                    continue
                event = FailureEvent.from_record(record)
                if event is not None:
                    events.append(event)
        return events

    def rebuild(self, conn: sqlite3.Connection | None = None) -> int:
        """Replace all rows with a fresh read of the audit JSONL."""
        events = self.read_events()
        owns_conn = conn is None
        try:
            connection = conn if conn is not None else self._connect()
            try:
                ensure_failures_schema(connection)
                connection.execute("DELETE FROM failures")
                connection.executemany(
                    f"INSERT INTO failures({', '.join(_FAILURE_COLUMNS)}) "
                    f"VALUES ({', '.join('?' for _ in _FAILURE_COLUMNS)})",
                    [
                        (
                            event.ts,
                            event.session,
                            event.task_id,
                            event.turn,
                            event.tool,
                            event.error_class,
                            event.path,
                            event.model,
                            event.provider,
                            event.attempt,
                            event.ladder_step,
                            1 if event.recovered else 0,
                            event.kind,
                        )
                        for event in events
                    ],
                )
                connection.commit()
            finally:
                if owns_conn:
                    connection.close()
        except sqlite3.Error as exc:
            self.last_error = f"{type(exc).__name__}: {exc}"
            return 0
        return len(events)

    # -- queries --------------------------------------------------------------

    def _query(self, sql: str, params: Iterable[Any] = ()) -> list[tuple[Any, ...]]:
        try:
            with closing(self._connect()) as conn:
                return list(conn.execute(sql, tuple(params)).fetchall())
        except sqlite3.Error as exc:
            self.last_error = f"{type(exc).__name__}: {exc}"
            return []

    def counts_by_class(self, *, kind: str = "failure") -> dict[str, int]:
        """Return `{error_class: count}` from the derived table."""
        rows = self._query(
            "SELECT error_class, COUNT(*) FROM failures WHERE kind = ? "
            "GROUP BY error_class",
            (kind,),
        )
        return {str(row[0]): int(row[1]) for row in rows}

    def counts_by_tool(self, *, kind: str = "failure") -> dict[str, int]:
        """Return `{tool: count}` from the derived table."""
        rows = self._query(
            "SELECT tool, COUNT(*) FROM failures WHERE kind = ? GROUP BY tool",
            (kind,),
        )
        return {str(row[0]): int(row[1]) for row in rows}

    def top_classes(self, *, days: int = 7, limit: int = 5) -> list[FailureSummary]:
        """Return the top failure classes in the last `days`, with tools/models."""
        cutoff = (datetime.now(timezone.utc) - timedelta(days=days)).isoformat()
        rows = self._query(
            "SELECT error_class, COUNT(*) AS n, tool, model FROM failures "
            "WHERE kind = 'failure' AND ts >= ? "
            "GROUP BY error_class, tool, model ORDER BY n DESC",
            (cutoff,),
        )
        merged: dict[str, dict[str, Any]] = {}
        for error_class, count, tool, model in rows:
            entry = merged.setdefault(
                str(error_class), {"count": 0, "tools": set(), "models": set()}
            )
            entry["count"] += int(count)
            if tool:
                entry["tools"].add(str(tool))
            if model:
                entry["models"].add(str(model))
        ordered = sorted(merged.items(), key=lambda item: item[1]["count"], reverse=True)
        return [
            FailureSummary(
                error_class=error_class,
                count=int(entry["count"]),
                tools=tuple(sorted(entry["tools"])),
                models=tuple(sorted(entry["models"])),
            )
            for error_class, entry in ordered[:limit]
        ]

    def decision_count(self) -> int:
        """Return the number of decision rows (never counted as failures)."""
        rows = self._query(
            "SELECT COUNT(*) FROM failures WHERE kind = 'decision' "
            "OR error_class IN (?, ?)",
            tuple(sorted(DECISION_CLASSES)),
        )
        return int(rows[0][0]) if rows else 0
