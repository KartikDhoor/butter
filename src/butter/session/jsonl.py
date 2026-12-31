"""Append-only JSONL session files with a crash-safe loader (Session 4.7).

Part 2 F7 and Part 3 Section 16 define the format: one JSON object per line at
`<workspace>/.butter/sessions/<id>.jsonl`. The first line is a header. Each
later line is one event (user, assistant with tool calls, tool result).

The writer appends bytes with a single `\\n` terminator, then flushes and
fsyncs, so a hard kill can only cut the last record. The loader splits on
`b"\\n"` only (never `str.splitlines`, which also splits on U+2028 and U+0085),
drops a cut or undecodable last line with a notice, stops at a bad middle line
and copies the file to `.corrupt`, and never runs a tool.
"""

from __future__ import annotations

import json
import os
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from butter.core import Message, ToolCall

SCHEMA_VERSION = 1
INTERRUPTED_OUTPUT = "interrupted: Butter closed before this tool finished"
REWRITE_RETRIES = 3
REWRITE_RETRY_DELAY = 0.05
ROLES = ("system", "user", "assistant", "tool")


class SessionWriteError(RuntimeError):
    """Raised when a session file cannot be written."""


def now_iso() -> str:
    """Return the current UTC time as an ISO string."""
    return datetime.now(timezone.utc).isoformat()


@dataclass(frozen=True)
class SessionHeader:
    """First line of a JSONL session file."""

    session_id: str
    started_at: str
    workspace: str
    provider: str
    model: str
    schema: int = SCHEMA_VERSION

    def to_record(self) -> dict[str, Any]:
        """Return the header as one JSON-ready record."""
        return {
            "t": now_iso(),
            "type": "header",
            "schema": self.schema,
            "session_id": self.session_id,
            "started_at": self.started_at,
            "workspace": self.workspace,
            "provider": self.provider,
            "model": self.model,
        }

    @classmethod
    def from_record(cls, data: Any) -> SessionHeader | None:
        """Build a header from a record, or None when the record is not a header."""
        if not isinstance(data, dict) or data.get("type") != "header":
            return None
        return cls(
            session_id=str(data.get("session_id", "")),
            started_at=str(data.get("started_at", data.get("t", ""))),
            workspace=str(data.get("workspace", "")),
            provider=str(data.get("provider", "")),
            model=str(data.get("model", "")),
            schema=int(data.get("schema", SCHEMA_VERSION)),
        )


def message_to_record(msg: Message) -> dict[str, Any]:
    """Convert one Message into a JSONL record."""
    record: dict[str, Any] = {
        "t": now_iso(),
        "type": msg.role,
        "content": msg.content,
    }
    if msg.tool_calls:
        record["tool_calls"] = [call.to_dict() for call in msg.tool_calls]
    if msg.tool_call_id is not None:
        record["tool_call_id"] = msg.tool_call_id
    if msg.tool_name is not None:
        record["tool"] = msg.tool_name
    if msg.meta:
        record["meta"] = msg.meta
    return record


def record_to_message(record: dict[str, Any]) -> Message:
    """Convert one JSONL record into a Message. Raises ValueError when invalid."""
    role = record.get("type")
    if role not in ROLES:
        raise ValueError(f"unknown record type {role!r}")
    raw_calls = record.get("tool_calls") or []
    if not isinstance(raw_calls, list):
        raise ValueError("tool_calls is not a list")
    calls: list[ToolCall] = []
    for item in raw_calls:
        if not isinstance(item, dict) or "id" not in item or "name" not in item:
            raise ValueError("tool call record is invalid")
        calls.append(ToolCall.from_dict(item))
    content = record.get("content", "")
    if not isinstance(content, str):
        raise ValueError("content is not a string")
    meta = record.get("meta") or {}
    if not isinstance(meta, dict):
        raise ValueError("meta is not a dict")
    return Message(
        role=role,
        content=content,
        tool_calls=calls,
        tool_call_id=record.get("tool_call_id"),
        tool_name=record.get("tool"),
        meta=meta,
    )


def _encode(record: dict[str, Any]) -> bytes:
    """Encode one record as UTF-8 JSON plus a single LF byte."""
    return json.dumps(record, ensure_ascii=False).encode("utf-8") + b"\n"


def persisted_view(messages: list[Message]) -> list[Message]:
    """Return the messages a session file must track.

    A leading system prompt is rebuilt on every run, so it is written once at
    the start of the file and never compared again. Compaction summaries are
    ordinary system messages and stay in the view.
    """
    if messages and messages[0].role == "system":
        return list(messages[1:])
    return list(messages)


class SessionWriter:
    """Append one record per event, flush and fsync each record."""

    def __init__(
        self,
        path: Path,
        header: SessionHeader,
        written: list[Message] | None = None,
        do_fsync: bool = True,
        create_file: bool = True,
    ) -> None:
        self.path = Path(path)
        self.header = header
        self.do_fsync = do_fsync
        self._written: list[dict[str, Any]] = [
            msg.to_dict() for msg in persisted_view(written or [])
        ]
        self.path.parent.mkdir(parents=True, exist_ok=True)
        if create_file and not self.path.exists():
            self._write_bytes(_encode(header.to_record()))

    def _write_bytes(self, data: bytes) -> None:
        """Append bytes, then flush and fsync."""
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with open(self.path, "ab") as handle:
                handle.write(data)
                handle.flush()
                if self.do_fsync:
                    os.fsync(handle.fileno())
        except OSError as exc:
            raise SessionWriteError(f"Failed to write session {self.path.name}: {exc}") from exc

    def append_message(self, msg: Message) -> None:
        """Append one message record as it happens."""
        self.append_record(message_to_record(msg))

    def append_record(self, record: dict[str, Any]) -> None:
        """Append one ready record and remember it.

        A writer created with `create_file=False` writes the header on the first
        record, so an empty session never leaves a file behind.
        """
        if not self.path.exists():
            self._write_bytes(_encode(self.header.to_record()))
        self._write_bytes(_encode(record))
        if record.get("type") in ROLES:
            message = record_to_message(record)
            self._written.append(message.to_dict())

    def ensure(self, messages: list[Message]) -> None:
        """Append only the new messages, or rewrite when the history changed."""
        view = [msg.to_dict() for msg in persisted_view(messages)]
        if view == self._written:
            return
        prefix_len = len(self._written)
        if view[:prefix_len] == self._written:
            persisted = persisted_view(messages)
            for msg in persisted[prefix_len:]:
                self.append_message(msg)
            return
        self.rewrite(messages)

    def rewrite(self, messages: list[Message]) -> None:
        """Replace the whole file atomically (used after compaction)."""
        lines = [_encode(self.header.to_record())]
        lines.extend(_encode(message_to_record(msg)) for msg in messages)
        temp_path = self.path.with_name(self.path.name + ".tmp")
        try:
            with open(temp_path, "wb") as handle:
                handle.write(b"".join(lines))
                handle.flush()
                if self.do_fsync:
                    os.fsync(handle.fileno())
            _replace_with_retry(temp_path, self.path)
        except OSError as exc:
            try:
                if temp_path.exists():
                    temp_path.unlink()
            except OSError:
                pass
            raise SessionWriteError(
                f"Failed to save session {self.path.name}: {exc}"
            ) from exc
        self._written = [msg.to_dict() for msg in persisted_view(messages)]


def _replace_with_retry(source: Path, target: Path) -> None:
    """os.replace with a few retries for transient Windows PermissionError."""
    for attempt in range(REWRITE_RETRIES):
        try:
            os.replace(source, target)
            return
        except PermissionError:
            if attempt == REWRITE_RETRIES - 1:
                raise
            time.sleep(REWRITE_RETRY_DELAY)


@dataclass
class SessionLoadResult:
    """Outcome of reading one JSONL session file."""

    session_id: str
    path: Path
    header: SessionHeader | None = None
    messages: list[Message] = field(default_factory=list)
    notices: list[str] = field(default_factory=list)
    corrupt_path: Path | None = None
    legacy: bool = False


def read_session(path: Path) -> SessionLoadResult:
    """Read one JSONL session file and never raise for bad content.

    A cut or undecodable last line is dropped. A bad middle line stops the
    load, copies the file to `<name>.corrupt`, and is reported. An assistant
    tool call with no result at the end gets a synthetic result.
    """
    path = Path(path)
    result = SessionLoadResult(session_id=path.stem, path=path)
    data = path.read_bytes()
    raw_lines = data.split(b"\n")
    trailing_partial = bool(raw_lines) and raw_lines[-1] != b""
    if raw_lines and raw_lines[-1] == b"":
        raw_lines.pop()

    if not raw_lines:
        result.notices.append("Session file is empty.")
        return result

    header: SessionHeader | None = None
    start_index = 0
    try:
        first = json.loads(raw_lines[0].decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        first = None
    header = SessionHeader.from_record(first)
    if header is not None:
        result.header = header
        result.session_id = header.session_id or path.stem
        start_index = 1
    else:
        result.notices.append("No session header found; reading records as-is.")
        result.header = SessionHeader(
            session_id=path.stem,
            started_at="",
            workspace="",
            provider="",
            model="",
        )

    last_index = len(raw_lines) - 1
    for index in range(start_index, len(raw_lines)):
        line = raw_lines[index]
        is_last = index == last_index
        if not line.strip():
            continue
        try:
            record = json.loads(line.decode("utf-8"))
            message = record_to_message(record)
        except (UnicodeDecodeError, json.JSONDecodeError, ValueError) as exc:
            if is_last:
                result.notices.append(
                    "Dropped an incomplete last record (the session stopped mid-write)."
                )
                break
            corrupt_target = path.with_name(path.name + ".corrupt")
            corrupt_path: Path | None = corrupt_target
            try:
                corrupt_target.write_bytes(data)
            except OSError:
                corrupt_path = None
            result.corrupt_path = corrupt_path
            where = f" and copied the file to {corrupt_path.name}" if corrupt_path else ""
            result.notices.append(
                f"Stopped at a bad record on line {index + 1} ({exc}){where}."
            )
            break
        result.messages.append(message)

    if trailing_partial and not result.notices:
        result.notices.append(
            "Dropped an incomplete last record (the session stopped mid-write)."
        )

    _add_missing_tool_results(result)
    return result


def _add_missing_tool_results(result: SessionLoadResult) -> None:
    """Add a synthetic result for a tool call that never finished."""
    if not result.messages:
        return
    last = result.messages[-1]
    if last.role != "assistant" or not last.tool_calls:
        return
    answered = {msg.tool_call_id for msg in result.messages if msg.role == "tool"}
    for call in last.tool_calls:
        if call.id in answered:
            continue
        result.messages.append(
            Message(
                role="tool",
                content=INTERRUPTED_OUTPUT,
                tool_call_id=call.id,
                tool_name=call.name,
                meta={"ok": False, "synthetic": True},
            )
        )
        result.notices.append(
            f"Added a synthetic result for interrupted tool call '{call.name}'."
        )


def count_records(path: Path) -> int:
    """Return the number of non-empty lines in a session file."""
    data = Path(path).read_bytes()
    return sum(1 for line in data.split(b"\n") if line.strip())
