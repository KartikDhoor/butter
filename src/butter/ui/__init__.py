"""Butter UI package."""

from butter.ui.commands import CommandHandler, SlashCommandRegistry, SlashCommandSpec
from butter.ui.diff import (
    SIDE_BY_SIDE_MIN_WIDTH,
    render_diff,
    render_unified_diff_text,
)
from butter.ui.editor_context import (
    EDITOR_CONTEXT_RELATIVE,
    SUMMARY_CAP_TOKENS,
    EditorContext,
    EditorContextError,
    EditorDiagnostic,
    apply_editor_context,
    format_editor_summary,
    parse_editor_context,
    read_editor_context,
)
from butter.ui.events import (
    ContextNotice,
    Event,
    EventBus,
    EventCallback,
    PermissionNeeded,
    ProviderCallFinished,
    ProviderCallStarted,
    TaskFinished,
    ThinkingDelta,
    ToolFinished,
    ToolRequested,
)
from butter.ui.input import (
    DEFAULT_SLASH_COMMANDS,
    PromptInput,
    SlashCompleter,
    build_key_bindings,
)
from butter.ui.spinner import ElapsedSpinner
from butter.ui.tui import (
    COLLAPSE_MAX_LINES,
    RISK_STYLES,
    RichRenderer,
    collapse_lines,
    format_status_footer,
)

__all__ = [
    "COLLAPSE_MAX_LINES",
    "CommandHandler",
    "ContextNotice",
    "DEFAULT_SLASH_COMMANDS",
    "EDITOR_CONTEXT_RELATIVE",
    "EditorContext",
    "EditorContextError",
    "EditorDiagnostic",
    "ElapsedSpinner",
    "Event",
    "EventBus",
    "EventCallback",
    "PermissionNeeded",
    "PromptInput",
    "ProviderCallFinished",
    "ProviderCallStarted",
    "RISK_STYLES",
    "RichRenderer",
    "SUMMARY_CAP_TOKENS",
    "SIDE_BY_SIDE_MIN_WIDTH",
    "SlashCommandRegistry",
    "SlashCommandSpec",
    "SlashCompleter",
    "TaskFinished",
    "ThinkingDelta",
    "ToolFinished",
    "ToolRequested",
    "apply_editor_context",
    "build_key_bindings",
    "collapse_lines",
    "format_editor_summary",
    "format_status_footer",
    "parse_editor_context",
    "read_editor_context",
    "render_diff",
    "render_unified_diff_text",
]
