"""Session persistence package for Butter."""

from butter.session.audit import REDACTED, AuditLogger, mask_secrets, mask_value
from butter.session.jsonl import (
    INTERRUPTED_OUTPUT,
    SessionHeader,
    SessionLoadResult,
    SessionWriter,
    read_session,
)
from butter.session.store import (
    SessionCorruptionError,
    SessionError,
    SessionInfo,
    SessionNotFoundError,
    SessionStore,
    SessionSummary,
    estimate_history_chars,
    estimate_message_chars,
)

__all__ = [
    "AuditLogger",
    "INTERRUPTED_OUTPUT",
    "REDACTED",
    "SessionHeader",
    "SessionLoadResult",
    "SessionWriter",
    "read_session",
    "SessionCorruptionError",
    "SessionError",
    "SessionInfo",
    "SessionNotFoundError",
    "SessionStore",
    "SessionSummary",
    "estimate_history_chars",
    "estimate_message_chars",
    "mask_secrets",
    "mask_value",
]
