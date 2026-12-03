"""Session persistence package for Butter."""

from butter.session.audit import REDACTED, AuditLogger, mask_secrets, mask_value
from butter.session.store import (
    SessionCorruptionError,
    SessionError,
    SessionInfo,
    SessionNotFoundError,
    SessionStore,
    estimate_history_chars,
    estimate_message_chars,
)

__all__ = [
    "AuditLogger",
    "REDACTED",
    "SessionCorruptionError",
    "SessionError",
    "SessionInfo",
    "SessionNotFoundError",
    "SessionStore",
    "estimate_history_chars",
    "estimate_message_chars",
    "mask_secrets",
    "mask_value",
]
