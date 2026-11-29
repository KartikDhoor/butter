"""Session persistence and context discipline for Butter.

Persists conversation history across runs as JSON files in .butter/sessions/,
supports resuming the most recent session or starting fresh, and enforces
context window discipline by truncating oldest turns when message history
exceeds the context character budget.
"""

from __future__ import annotations

import json
import os
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from butter.core import Message


class SessionError(Exception):
    """Base exception for session operations."""


class SessionNotFoundError(SessionError):
    """Raised when a requested session file does not exist."""


class SessionCorruptionError(SessionError):
    """Raised when a session file cannot be parsed or contains invalid data."""


@dataclass(frozen=True)
class SessionInfo:
    """Summary metadata for a stored session."""

    id: str
    updated_at: str
    message_count: int
    path: Path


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
    """Manages session persistence, listing, resumption, and truncation."""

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
            max_context_chars: Character budget for loaded session history (~4000 tokens).
            max_retained_sessions: Maximum sessions to retain before pruning oldest.
        """
        if sessions_dir is not None:
            self.sessions_dir = Path(sessions_dir).resolve()
        elif workspace is not None:
            self.sessions_dir = Path(workspace).resolve() / ".butter" / "sessions"
        else:
            self.sessions_dir = Path.cwd().resolve() / ".butter" / "sessions"

        self.max_context_chars = max_context_chars
        self.max_retained_sessions = max_retained_sessions

    def _ensure_dir(self) -> None:
        """Ensure session storage directory exists."""
        self.sessions_dir.mkdir(parents=True, exist_ok=True)

    def create_session_id(self) -> str:
        """Generate a unique, chronological session identifier."""
        timestamp = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
        suffix = uuid.uuid4().hex[:6]
        return f"{timestamp}_{suffix}"

    def save(self, session_id: str, messages: list[Message]) -> Path:
        """Persist message history to disk crash-safely (write to temp then rename).

        Args:
            session_id: Unique session identifier.
            messages: List of Message objects in the conversation history.

        Returns:
            The Path to the persisted session file.
        """
        self._ensure_dir()
        target_path = self.sessions_dir / f"{session_id}.json"
        temp_path = self.sessions_dir / f"{session_id}.json.tmp"

        payload: dict[str, Any] = {
            "id": session_id,
            "version": 1,
            "updated_at": datetime.now(timezone.utc).isoformat(),
            "messages": [m.to_dict() for m in messages],
        }

        try:
            with open(temp_path, "w", encoding="utf-8") as f:
                json.dump(payload, f, indent=2, ensure_ascii=False)
            os.replace(temp_path, target_path)
        except Exception as exc:
            if temp_path.exists():
                try:
                    temp_path.unlink()
                except OSError:
                    pass
            raise SessionError(f"Failed to save session {session_id}: {exc}") from exc

        self.prune_old_sessions()
        return target_path

    def load(self, session_id: str) -> list[Message]:
        """Load raw conversation history from disk without truncation.

        Args:
            session_id: Unique session identifier.

        Returns:
            List of deserialized Message objects.

        Raises:
            SessionNotFoundError: If session file does not exist.
            SessionCorruptionError: If file is corrupted or contains invalid data.
        """
        target_path = self.sessions_dir / f"{session_id}.json"
        if not target_path.exists():
            raise SessionNotFoundError(f"Session not found: {session_id}")

        try:
            with open(target_path, "r", encoding="utf-8") as f:
                data = json.load(f)
        except Exception as exc:
            raise SessionCorruptionError(
                f"Corrupted session file '{target_path.name}': {exc}"
            ) from exc

        if isinstance(data, dict) and "messages" in data:
            raw_messages = data["messages"]
        elif isinstance(data, list):
            raw_messages = data
        else:
            raise SessionCorruptionError(
                f"Corrupted session file '{target_path.name}': "
                "expected dictionary with 'messages' list"
            )

        if not isinstance(raw_messages, list):
            raise SessionCorruptionError(
                f"Corrupted session file '{target_path.name}': 'messages' field is not a list"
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

        return messages

    def truncate_history(
        self, messages: list[Message], max_chars: int | None = None
    ) -> tuple[list[Message], bool]:
        """Truncate oldest turns to stay within the character context budget.

        Preserves the leading system message (if present) and appends a truncation
        notice so the model is aware earlier context was dropped. Avoids leaving
        orphaned tool response messages at the boundary.

        Args:
            messages: List of messages to check and potentially truncate.
            max_chars: Character budget (defaults to self.max_context_chars).

        Returns:
            Tuple of (truncated_messages, was_truncated).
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

        # Drop oldest messages from front of rest until remaining fit within budget
        while rest and estimate_history_chars(rest) > available_chars:
            rest.pop(0)

        # Ensure we do not start rest on an orphaned tool result
        while rest and rest[0].role == "tool":
            rest.pop(0)

        truncated: list[Message] = []
        if system_msg:
            truncated.append(system_msg)
        truncated.append(notice)
        truncated.extend(rest)

        return truncated, True

    def load_with_budget(
        self, session_id: str, max_chars: int | None = None
    ) -> tuple[list[Message], bool]:
        """Load session and apply context truncation if necessary.

        Args:
            session_id: Session identifier.
            max_chars: Optional character limit override.

        Returns:
            Tuple of (messages, was_truncated).
        """
        raw_messages = self.load(session_id)
        return self.truncate_history(raw_messages, max_chars=max_chars)

    def list_sessions(self) -> list[SessionInfo]:
        """List all stored sessions sorted by last updated timestamp (newest first)."""
        if not self.sessions_dir.exists():
            return []

        sessions: list[SessionInfo] = []
        for path in self.sessions_dir.glob("*.json"):
            if path.name.endswith(".tmp"):
                continue
            try:
                with open(path, "r", encoding="utf-8") as f:
                    data = json.load(f)
                if isinstance(data, dict):
                    sess_id = data.get("id", path.stem)
                    updated_at = data.get("updated_at")
                    if not updated_at:
                        mtime = path.stat().st_mtime
                        updated_at = datetime.fromtimestamp(mtime, timezone.utc).isoformat()
                    msg_count = len(data.get("messages", []))
                elif isinstance(data, list):
                    sess_id = path.stem
                    mtime = path.stat().st_mtime
                    updated_at = datetime.fromtimestamp(mtime, timezone.utc).isoformat()
                    msg_count = len(data)
                else:
                    continue
                sessions.append(
                    SessionInfo(
                        id=sess_id,
                        updated_at=updated_at,
                        message_count=msg_count,
                        path=path,
                    )
                )
            except Exception:
                # File exists but cannot be parsed as JSON; include so caller can detect corruption
                try:
                    mtime = path.stat().st_mtime
                    updated_at = datetime.fromtimestamp(mtime, timezone.utc).isoformat()
                    sessions.append(
                        SessionInfo(
                            id=path.stem,
                            updated_at=updated_at,
                            message_count=0,
                            path=path,
                        )
                    )
                except OSError:
                    continue

        sessions.sort(key=lambda s: s.updated_at, reverse=True)
        return sessions

    def get_most_recent_session_id(self) -> str | None:
        """Return the identifier of the most recently updated session, or None."""
        sessions = self.list_sessions()
        return sessions[0].id if sessions else None

    def prune_old_sessions(self) -> list[str]:
        """Prune older sessions beyond max_retained_sessions retention limit."""
        sessions = self.list_sessions()
        pruned_ids: list[str] = []
        if len(sessions) > self.max_retained_sessions:
            to_remove = sessions[self.max_retained_sessions :]
            for sess in to_remove:
                try:
                    if sess.path.exists():
                        sess.path.unlink()
                    pruned_ids.append(sess.id)
                except OSError:
                    pass
        return pruned_ids
