"""Butter UI package."""

from butter.ui.commands import CommandHandler, SlashCommandRegistry, SlashCommandSpec
from butter.ui.diff import (
    SIDE_BY_SIDE_MIN_WIDTH,
    render_diff,
    render_unified_diff_text,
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
    "SIDE_BY_SIDE_MIN_WIDTH",
    "SlashCommandRegistry",
    "SlashCommandSpec",
    "SlashCompleter",
    "TaskFinished",
    "ThinkingDelta",
    "ToolFinished",
    "ToolRequested",
    "build_key_bindings",
    "collapse_lines",
    "format_status_footer",
    "render_diff",
    "render_unified_diff_text",
]
