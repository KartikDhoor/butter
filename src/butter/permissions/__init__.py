"""Butter permissions and workspace security package."""

from butter.permissions.engine import (
    DEFAULT_SENSITIVE_PATTERNS,
    Grant,
    NeedsAsk,
    PermissionContext,
    PermissionEngine,
    PermissionMode,
    PromptChoice,
    is_sensitive_path,
)
from butter.permissions.guard import PathEscape, WorkspaceGuard
from butter.permissions.policy import PermissionPolicy
from butter.permissions.prompt_ui import (
    format_plain_panel,
    prompt_user_permission,
    render_permission_panel,
)

__all__ = [
    "DEFAULT_SENSITIVE_PATTERNS",
    "Grant",
    "NeedsAsk",
    "PathEscape",
    "PermissionContext",
    "PermissionEngine",
    "PermissionMode",
    "PermissionPolicy",
    "PromptChoice",
    "WorkspaceGuard",
    "format_plain_panel",
    "is_sensitive_path",
    "prompt_user_permission",
    "render_permission_panel",
]
