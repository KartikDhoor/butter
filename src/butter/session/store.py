"""Session persistence and context discipline for Butter.

Session 4.7 stores history as append-only JSONL in
`<workspace>/.butter/sessions/<id>.jsonl`: one header line, then one record per
event. The loader is crash-safe (see `butter.session.jsonl`). Old 1.7 JSON
sessions still load read-only and are written as JSONL on the next save, with
the old file renamed `.bak` (never deleted).

Context truncation (`truncate_history`) is unchanged: it keeps the newest turns
inside a character budget for callers that want a bounded view.
"""

from __future__ import annotations

import itertools
import json
import os
import re
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterable

from butter.core import Message
from butter.session.audit import mask_secrets
from butter.session.jsonl import (
    SessionHeader,
    SessionLoadResult,
    SessionWriter,
    now_iso,
    read_session,
)


class SessionError(Exception):
    """Base exception for session operations."""


class SessionNotFoundError(SessionError):
    """Raised when a requested session file does not exist."""


class SessionCorruptionError(SessionError):
    """Raised when a legacy JSON session file cannot be parsed."""


@dataclass(frozen=True)
class SessionInfo:
    """Summary metadata for a stored session."""

    id: str
    updated_at: str
    message_count: int
    path: Path
    readable: bool = True


@dataclass(frozen=True)
class SessionSummary:
    """One row of the `/sessions` table."""

    id: str
    short_id: str
    started_at: str
    last_activity: str
    message_count: int
    title: str
    readable: bool = True
    path: Path | None = None


def session_title(text: str, limit: int = 60) -> str:
    """Turn the first user message into a one-line, masked title."""
    cleaned = re.sub(r"[\x00-\x1f\x7f]", " ", text)
    cleaned = " ".join(mask_secrets(cleaned).split())
    if len(cleaned) > limit:
        return cleaned[: limit - 3].rstrip() + "..."
    return cleaned


def short_session_id(session_id: str) -> str:
    """Return the short form shown in `/sessions` (time and random suffix)."""
    if len(session_id) > 9 and session_id[8] == "_":
        return session_id[9:]
    return session_id[:16]


def same_workspace(left: str, right: Path | str) -> bool:
    """Compare two paths in a case-insensitive way on Windows."""
    try:
        left_path = Path(left).resolve()
    except OSError:
        return False
    try:
        right_path = Path(right).resolve()
    except OSError:
        return False
    return os.path.normcase(str(left_path)) == os.path.normcase(str(right_path))

def estimate_message_chars(msg: Message) -> int:
    """Estimate character size of a message including content and tool calls."""
    size = len(msg.content or "")
    for call in msg.tool_calls:
        size += len(call.name)
        try:
            size += len(json.dumps(call.arguments))
        except (TypeError, ValueError):
            size += len(str(call.arguments))
    if msg.tool_name:
        size += len(msg.tool_name)
    return size


def estimate_history_chars(messages: list[Message]) -> int:
    """Estimate total character size of a conversation history."""
    return sum(estimate_message_chars(m) for m in messages)


class SessionStore:
    """Manages JSONL session persistence, listing, resumption, and truncation."""

    def __init__(
        self,
        workspace: Path | str | None = None,
        sessions_dir: Path | str | None = None,
        max_context_chars: int = 16000,
        max_retained_sessions: int = 30,
    ) -> None:
        """Initialize SessionStore.

        Args:
            workspace: The workspace root directory (default: current directory).
            sessions_dir: Explicit session directory override (for testing).
            max_context_chars: Character budget for loaded session history.
            max_retained_sessions: Maximum sessions to retain before pruning oldest.
        """
        if sessions_dir is not None:
            self.sessions_dir = Path(sessions_dir).resolve()
        elif workspace is not None:
            self.sessions_dir = Path(workspace).resolve() / ".butter" / "sessions"
        else:
            self.sessions_dir = Path.cwd().resolve() / ".butter" / "sessions"

        if workspace is not None:
            self.workspace = Path(workspace).resolve()
        elif self.sessions_dir.name == "sessions" and self.sessions_dir.parent.name == ".butter":
            self.workspace = self.sessions_dir.parent.parent
        else:
            self.workspace = self.sessions_dir.parent

        self.max_context_chars = max_context_chars
        self.max_retained_sessions = max_retained_sessions

    def _ensure_dir(self) -> None:
        """Ensure the session directory and the `.butter/.gitignore` exist."""
        self.sessions_dir.mkdir(parents=True, exist_ok=True)
        butter_dir = self.sessions_dir.parent
        gitignore = butter_dir / ".gitignore"
        if butter_dir.name == ".butter" and not gitignore.exists():
            gitignore.write_text("*\n", encoding="utf-8")

    def create_session_id(self) -> str:
        """Generate a unique, chronological session identifier."""
        timestamp = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
        suffix = uuid.uuid4().hex[:6]
        return f"{timestamp}_{suffix}"

    def session_path(self, session_id: str) -> Path:
        """Return the file for a session, preferring JSONL over legacy JSON."""
        jsonl_path = self.sessions_dir / f"{session_id}.jsonl"
        if jsonl_path.exists():
            return jsonl_path
        legacy_path = self.sessions_dir / f"{session_id}.json"
        if legacy_path.exists():
            return legacy_path
        return jsonl_path

    def _default_header(
        self,
        session_id: str,
        provider: str = "",
        model: str = "",
    ) -> SessionHeader:
        """Build a header with the current time and workspace."""
        return SessionHeader(
            session_id=session_id,
            started_at=now_iso(),
            workspace=str(self.workspace),
            provider=provider,
            model=model,
        )

    def open_writer(
        self,
        session_id: str,
        provider: str = "",
        model: str = "",
        written: list[Message] | None = None,
        create_file: bool = True,
    ) -> SessionWriter:
        """Open (or continue) the JSONL file for a session."""
        self._ensure_dir()
        path = self.sessions_dir / f"{session_id}.jsonl"
        return SessionWriter(
            path,
            self._default_header(session_id, provider, model),
            written,
            create_file=create_file,
        )

    def save(
        self,
        session_id: str,
        messages: list[Message],
        provider: str = "",
        model: str = "",
    ) -> Path:
        """Write the whole session atomically as JSONL.

        Legacy `<id>.json` files are renamed to `<id>.json.bak` after a
        successful write; they are never deleted.
        """
        self._ensure_dir()
        target_path = self.sessions_dir / f"{session_id}.jsonl"
        writer = SessionWriter(
            target_path, self._default_header(session_id, provider, model)
        )
        writer.rewrite(messages)
        self.retire_legacy_file(session_id)
        self.prune_old_sessions(protected={session_id})
        return target_path

    def retire_legacy_file(self, session_id: str) -> None:
        """Rename an old JSON session to `.bak` once JSONL exists."""
        legacy_path = self.sessions_dir / f"{session_id}.json"
        if not legacy_path.exists():
            return
        backup_path = self.sessions_dir / f"{session_id}.json.bak"
        try:
            if backup_path.exists():
                backup_path.unlink()
            legacy_path.rename(backup_path)
        except OSError:
            pass

    def load_session(self, session_id: str) -> SessionLoadResult:
        """Load one session with notices, never re-running a tool.

        Raises:
            SessionNotFoundError: If no JSONL or legacy JSON file exists.
        """
        path = self.session_path(session_id)
        if not path.exists():
            raise SessionNotFoundError(f"Session not found: {session_id}")
        if path.suffix == ".jsonl":
            return read_session(path)
        return self._load_legacy(path)

    def _load_legacy(self, path: Path) -> SessionLoadResult:
        """Read one old 1.7 JSON session file read-only."""
        try:
            with open(path, "r", encoding="utf-8") as handle:
                data = json.load(handle)
        except Exception as exc:
            raise SessionCorruptionError(
                f"Corrupted session file '{path.name}': {exc}"
            ) from exc

        if isinstance(data, dict) and "messages" in data:
            raw_messages = data["messages"]
        elif isinstance(data, list):
            raw_messages = data
        else:
            raise SessionCorruptionError(
                f"Corrupted session file '{path.name}': "
                "expected dictionary with 'messages' list"
            )
        if not isinstance(raw_messages, list):
            raise SessionCorruptionError(
                f"Corrupted session file '{path.name}': 'messages' field is not a list"
            )

        messages: list[Message] = []
        for index, item in enumerate(raw_messages):
            if not isinstance(item, dict):
                raise SessionCorruptionError(
                    f"Corrupted session message at index {index}: "
                    f"expected dict, got {type(item).__name__}"
                )
            try:
                messages.append(Message.from_dict(item))
            except Exception as exc:
                raise SessionCorruptionError(
                    f"Corrupted message data at index {index}: {exc}"
                ) from exc

        updated_at = ""
        if isinstance(data, dict):
            updated_at = str(data.get("updated_at", ""))
        header = SessionHeader(
            session_id=str(data.get("id", path.stem)) if isinstance(data, dict) else path.stem,
            started_at=updated_at,
            workspace=str(self.workspace),
            provider="",
            model="",
        )
        return SessionLoadResult(
            session_id=header.session_id,
            path=path,
            header=header,
            messages=messages,
            notices=[
                "Loaded a legacy JSON session. It is written as JSONL on the next save."
            ],
            legacy=True,
        )

    def load(self, session_id: str) -> list[Message]:
        """Load raw conversation history from disk without truncation."""
        return self.load_session(session_id).messages

    def load_with_budget(
        self, session_id: str, max_chars: int | None = None
    ) -> tuple[list[Message], bool]:
        """Load a session and truncate oldest turns to the context budget."""
        messages = self.load(session_id)
        return self.truncate_history(messages, max_chars=max_chars)

    def list_sessions(self) -> list[SessionInfo]:
        """List stored sessions newest first (JSONL preferred over legacy JSON)."""
        if not self.sessions_dir.exists():
            return []

        paths: dict[str, Path] = {}
        for path in self.sessions_dir.glob("*.jsonl"):
            paths[path.stem] = path
        for path in self.sessions_dir.glob("*.json"):
            if path.name.endswith((".tmp", ".bak")):
                continue
            paths.setdefault(path.stem, path)

        sessions: list[SessionInfo] = []
        for session_id, path in paths.items():
            try:
                if path.suffix == ".jsonl":
                    result = read_session(path)
                    updated_at = (result.header.started_at if result.header else "") or ""
                    count = len(result.messages)
                else:
                    with open(path, "r", encoding="utf-8") as handle:
                        data = json.load(handle)
                    updated_at = str(data.get("updated_at", "")) if isinstance(data, dict) else ""
                    if isinstance(data, dict):
                        count = len(data.get("messages", []))
                    elif isinstance(data, list):
                        count = len(data)
                    else:
                        count = 0
                if not updated_at:
                    updated_at = datetime.fromtimestamp(
                        path.stat().st_mtime, timezone.utc
                    ).isoformat()
                sessions.append(
                    SessionInfo(
                        id=session_id,
                        updated_at=updated_at,
                        message_count=count,
                        path=path,
                    )
                )
            except Exception:
                try:
                    updated_at = datetime.fromtimestamp(
                        path.stat().st_mtime, timezone.utc
                    ).isoformat()
                except OSError:
                    continue
                sessions.append(
                    SessionInfo(
                        id=session_id,
                        updated_at=updated_at,
                        message_count=0,
                        path=path,
                        readable=False,
                    )
                )

        sessions.sort(key=lambda s: s.updated_at, reverse=True)
        return sessions

    def get_most_recent_session_id(self, skip_empty: bool = True) -> str | None:
        """Return the identifier of the most recent non-empty session, or None."""
        sessions = self.list_sessions()
        if skip_empty:
            sessions = [
                sess for sess in sessions if sess.message_count > 0 or not sess.readable
            ]
        return sessions[0].id if sessions else None

    def find_session_ids(self, prefix: str) -> list[str]:
        """Return every stored session id that starts with `prefix`."""
        if not self.sessions_dir.exists():
            return []
        ids: set[str] = {path.stem for path in self.sessions_dir.glob("*.jsonl")}
        for path in self.sessions_dir.glob("*.json"):
            if path.name.endswith((".tmp", ".bak")):
                continue
            ids.add(path.stem)
        return sorted(session_id for session_id in ids if session_id.startswith(prefix))

    def session_workspace(self, session_id: str) -> str:
        """Return the workspace recorded in a session header ('' if unknown)."""
        path = self.session_path(session_id)
        if not path.exists() or path.suffix != ".jsonl":
            return str(self.workspace)
        try:
            with open(path, "rb") as handle:
                header = SessionHeader.from_record(
                    json.loads(handle.readline().decode("utf-8") or "null")
                )
        except (OSError, UnicodeDecodeError, json.JSONDecodeError):
            return ""
        return header.workspace if header is not None else ""

    def summarize_session(self, path: Path) -> SessionSummary:
        """Read only the header, the first user record and a line count."""
        id_stem = path.stem
        started_at = ""
        last_activity = ""
        title = ""
        count = 0
        try:
            if path.suffix == ".jsonl":
                with open(path, "rb") as handle:
                    header_line = handle.readline()
                    try:
                        first_record = json.loads(header_line.decode("utf-8"))
                    except (UnicodeDecodeError, json.JSONDecodeError):
                        first_record = None
                    header = SessionHeader.from_record(first_record)
                    if header is None and first_record is None:
                        raise ValueError("session file has no readable header")
                    if header is not None:
                        started_at = header.started_at
                        id_stem = header.session_id or id_stem
                    lines = handle if header is not None else itertools.chain(
                        [header_line], handle
                    )
                    for line in lines:
                        if not line.strip():
                            continue
                        count += 1
                        if not title and b'"user"' in line:
                            try:
                                record = json.loads(line.decode("utf-8"))
                            except (UnicodeDecodeError, json.JSONDecodeError):
                                continue
                            if record.get("type") == "user":
                                title = session_title(str(record.get("content", "")))
            else:
                with open(path, "r", encoding="utf-8") as handle:
                    data = json.load(handle)
                if isinstance(data, dict):
                    started_at = str(data.get("updated_at", ""))
                    raw_messages = data.get("messages", [])
                else:
                    raw_messages = data
                count = len(raw_messages) if isinstance(raw_messages, list) else 0
                for item in raw_messages if isinstance(raw_messages, list) else []:
                    if isinstance(item, dict) and item.get("role") == "user":
                        title = session_title(str(item.get("content", "")))
                        break
            last_activity = datetime.fromtimestamp(
                path.stat().st_mtime, timezone.utc
            ).isoformat()
        except (OSError, ValueError, json.JSONDecodeError):
            return SessionSummary(
                id=id_stem,
                short_id=short_session_id(id_stem),
                started_at="",
                last_activity="",
                message_count=0,
                title="(unreadable)",
                readable=False,
                path=path,
            )
        return SessionSummary(
            id=id_stem,
            short_id=short_session_id(id_stem),
            started_at=started_at,
            last_activity=last_activity,
            message_count=count,
            title=title or "(no user message yet)",
            readable=True,
            path=path,
        )

    def list_session_summaries(self, limit: int = 20) -> list[SessionSummary]:
        """List the most recent sessions for this workspace, newest first."""
        if not self.sessions_dir.exists():
            return []
        paths: dict[str, Path] = {}
        for path in self.sessions_dir.glob("*.jsonl"):
            paths[path.stem] = path
        for path in self.sessions_dir.glob("*.json"):
            if path.name.endswith((".tmp", ".bak")):
                continue
            paths.setdefault(path.stem, path)
        summaries = [self.summarize_session(path) for path in paths.values()]
        summaries.sort(key=lambda summary: summary.last_activity, reverse=True)
        return summaries[:limit]

    def prune_old_sessions(
        self, protected: Iterable[str] = ()
    ) -> list[str]:
        """Prune older sessions beyond the retention limit, keeping protected ids."""
        keep = set(protected)
        sessions = self.list_sessions()
        pruned_ids: list[str] = []
        kept = 0
        for sess in sessions:
            if sess.message_count == 0 and sess.readable:
                # A header-only file is not a session; it never uses a slot.
                continue
            if kept < self.max_retained_sessions or sess.id in keep:
                kept += 1
                continue
            try:
                if sess.path.exists():
                    sess.path.unlink()
                pruned_ids.append(sess.id)
            except OSError:
                pass
        return pruned_ids

    def truncate_history(
        self, messages: list[Message], max_chars: int | None = None
    ) -> tuple[list[Message], bool]:
        """Truncate oldest turns to stay within the character context budget.

        Preserves the leading system message (if present) and appends a truncation
        notice so the model is aware earlier context was dropped. Avoids leaving
        orphaned tool response messages at the boundary.
        """
        limit = max_chars if max_chars is not None else self.max_context_chars
        if not messages or estimate_history_chars(messages) <= limit:
            return list(messages), False

        system_msg: Message | None = None
        rest: list[Message] = list(messages)

        if rest and rest[0].role == "system":
            system_msg = rest.pop(0)

        notice = Message(
            role="system",
            content="[Earlier conversation turns truncated to fit context budget.]",
        )

        reserved_chars = estimate_message_chars(notice)
        if system_msg:
            reserved_chars += estimate_message_chars(system_msg)

        available_chars = max(0, limit - reserved_chars)

        while rest and estimate_history_chars(rest) > available_chars:
            rest.pop(0)

        while rest and rest[0].role == "tool":
            rest.pop(0)

        truncated: list[Message] = []
        if system_msg:
            truncated.append(system_msg)
        truncated.append(notice)
        truncated.extend(rest)

        return truncated, True


__all__ = [
    "SessionCorruptionError",
    "SessionError",
    "SessionInfo",
    "SessionNotFoundError",
    "SessionStore",
    "SessionSummary",
    "estimate_history_chars",
    "estimate_message_chars",
    "same_workspace",
    "session_title",
]
