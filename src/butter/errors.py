"""Centralized friendly error table, classification, and formatting (Part 2 Section 17)."""

from __future__ import annotations

import json
import re
import tomllib
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path

from butter.providers.base import (
    AuthError,
    ContextOverflow,
    ModelNotFound,
    ProviderUnavailable,
    RateLimited,
)
from butter.providers.ollama import OllamaConnectionError, OllamaModelNotFoundError
from butter.session.audit import mask_secrets
from butter.session.store import SessionCorruptionError, SessionNotFoundError
from butter.tools.registry import ToolNotFoundError
from butter.tools.validator import SchemaValidationError


@dataclass(frozen=True)
class ErrorSpec:
    """Specification for a user-facing and tool-facing error class."""

    kind: str
    exit_code: int
    user_message: str
    tool_message: str


ERROR_TABLE: dict[str, ErrorSpec] = {
    "ollama_not_running": ErrorSpec(
        kind="ollama_not_running",
        exit_code=1,
        user_message=(
            "Cannot reach Ollama at http://localhost:11434.\n"
            "Start it with 'ollama serve' and retry."
        ),
        tool_message="Provider connection failed. Start Ollama with 'ollama serve' and retry.",
    ),
    "model_not_installed": ErrorSpec(
        kind="model_not_installed",
        exit_code=1,
        user_message=(
            "Requested model is not installed.\n"
            "Run 'ollama pull <model>' or switch with '/model <name>'."
        ),
        tool_message="Model not found. Pull the model or switch with '/model <name>'.",
    ),
    "model_loading_slowly": ErrorSpec(
        kind="model_loading_slowly",
        exit_code=1,
        user_message=(
            "Model is loading slowly or warming up.\n"
            "Wait a moment or try '/preset 3b' if the model is too large for VRAM."
        ),
        tool_message="Model loading slowly; wait or try '/preset 3b'.",
    ),
    "context_too_large": ErrorSpec(
        kind="context_too_large",
        exit_code=1,
        user_message=(
            "The conversation exceeded the model's context window.\n"
            "Run '/compact', '/clear', or switch to a smaller model."
        ),
        tool_message="Context window exceeded. Run '/compact', '/clear', or use a smaller model.",
    ),
    "malformed_tool_call": ErrorSpec(
        kind="malformed_tool_call",
        exit_code=1,
        user_message=(
            "The model produced a malformed tool call that could not be repaired.\n"
            "Rephrase your request or try a larger model preset."
        ),
        tool_message="Malformed tool call. Return valid JSON matching the tool schema.",
    ),
    "api_key_invalid": ErrorSpec(
        kind="api_key_invalid",
        exit_code=1,
        user_message=(
            "Authentication failed: API key is missing or invalid.\n"
            "Check your environment variable, keyring, or config.toml and retry."
        ),
        tool_message="API authentication failed. Check the configured API key.",
    ),
    "api_rate_limit": ErrorSpec(
        kind="api_rate_limit",
        exit_code=1,
        user_message=(
            "The provider rate-limited this request (HTTP 429).\n"
            "Wait a moment and retry, or switch to a local model with '/provider ollama'."
        ),
        tool_message="Provider rate limit hit (429). Wait and retry or use a local model.",
    ),
    "path_outside_workspace": ErrorSpec(
        kind="path_outside_workspace",
        exit_code=1,
        user_message=(
            "Path confinement escape blocked: path is outside the workspace.\n"
            "Use a relative path inside the active workspace."
        ),
        tool_message="Path confinement escape blocked: path is outside the workspace.",
    ),
    "command_denied_by_denylist": ErrorSpec(
        kind="command_denied_by_denylist",
        exit_code=1,
        user_message=(
            "Command blocked by the safety denylist.\n"
            "Use a safer alternative or run the command manually outside Butter."
        ),
        tool_message="Command blocked by the safety denylist. Choose a safer command.",
    ),
    "provider_unavailable": ErrorSpec(
        kind="provider_unavailable",
        exit_code=1,
        user_message=(
            "Cannot reach the model provider endpoint.\n"
            "Check that Ollama or the endpoint is running and the URL is right, then retry."
        ),
        tool_message=(
            "Provider endpoint is unavailable. Check that it is running and the URL is right."
        ),
    ),
    "provider_timeout": ErrorSpec(
        kind="provider_timeout",
        exit_code=1,
        user_message=(
            "The model provider timed out waiting for a response.\n"
            "Check that Ollama or the endpoint is running and the URL is right, then retry."
        ),
        tool_message="Provider request timed out. Check the endpoint and retry.",
    ),
    "offline_refusal": ErrorSpec(
        kind="offline_refusal",
        exit_code=2,
        user_message=(
            "Network access is disabled by --offline or --no-web.\n"
            "Re-run without --offline/--no-web or switch to a local provider."
        ),
        tool_message="Network tool disabled in this session (--offline/--no-web).",
    ),
    "invalid_config": ErrorSpec(
        kind="invalid_config",
        exit_code=2,
        user_message=(
            "Configuration is invalid.\n"
            "Fix the syntax or value in your config file or environment variables and retry."
        ),
        tool_message="Invalid configuration. Check config.toml/config.json and retry.",
    ),
    "corrupt_session": ErrorSpec(
        kind="corrupt_session",
        exit_code=1,
        user_message=(
            "Session file could not be loaded or is corrupted.\n"
            "Start a fresh session with '--new' or list sessions with '/sessions'."
        ),
        tool_message="Session file is unreadable or corrupt. Use '--new' to start fresh.",
    ),
    "permission_denied": ErrorSpec(
        kind="permission_denied",
        exit_code=1,
        user_message=(
            "Permission denied for this operation.\n"
            "Approve the prompt or adjust the mode with '/mode'."
        ),
        tool_message="Permission denied for tool.",
    ),
    "file_not_found": ErrorSpec(
        kind="file_not_found",
        exit_code=1,
        user_message=(
            "File not found.\n"
            "Check the path with 'list_files' or 'search_files' and retry."
        ),
        tool_message="File not found: check the path and retry.",
    ),
    "tool_argument_error": ErrorSpec(
        kind="tool_argument_error",
        exit_code=1,
        user_message=(
            "Tool call failed schema or argument validation.\n"
            "Check the required tool arguments and retry."
        ),
        tool_message="Schema validation error for tool arguments.",
    ),
    "unknown_slash_command": ErrorSpec(
        kind="unknown_slash_command",
        exit_code=1,
        user_message=(
            "Unknown command.\n"
            "Type '/help' to see available slash commands."
        ),
        tool_message="Unknown slash command. Type '/help' for available commands.",
    ),
    "keyboard_interrupt": ErrorSpec(
        kind="keyboard_interrupt",
        exit_code=130,
        user_message="Cancelled by user.",
        tool_message="Operation cancelled by user.",
    ),
    "unexpected_error": ErrorSpec(
        kind="unexpected_error",
        exit_code=1,
        user_message=(
            "An unexpected error occurred.\n"
            "Re-run with '--verbose' or inspect the audit log for details."
        ),
        tool_message="Unexpected error occurred.",
    ),
}

_WIN_ABS_PATH_RE = re.compile(r"(?<![A-Za-z0-9_])([A-Za-z]:\\[^\s'\",;)]+)")
_POSIX_ABS_PATH_RE = re.compile(r"(?<![A-Za-z0-9_:/])(/(?:[^\s/'\",;)]+/)+[^\s'\",;)]*)")
_TRACEBACK_RE = re.compile(r"Traceback \(most recent call last\):.*", re.DOTALL)


def _strip_traceback(text: str) -> str:
    """Remove any embedded Python traceback block from user-facing text."""
    return _TRACEBACK_RE.sub("", text).strip()


def _scrub_outside_paths(text: str, workspace_root: Path | None = None) -> str:
    """Replace absolute filesystem paths outside workspace_root with their base name."""
    ws_resolved = workspace_root.resolve() if workspace_root is not None else None

    def _replace_path(match: re.Match[str]) -> str:
        raw = match.group(1)
        if "://" in raw:
            return raw
        try:
            candidate = Path(raw)
            if ws_resolved is not None:
                try:
                    resolved = candidate.resolve()
                    if resolved == ws_resolved or ws_resolved in resolved.parents:
                        return raw
                except OSError:
                    pass
            return candidate.name or "<path>"
        except OSError:
            return "<path>"

    scrubbed = _WIN_ABS_PATH_RE.sub(_replace_path, text)
    scrubbed = _POSIX_ABS_PATH_RE.sub(_replace_path, scrubbed)
    return scrubbed


def sanitize_message(
    text: str,
    *,
    workspace_root: Path | None = None,
    extra_secrets: Iterable[str] = (),
    keep_paths: bool = False,
) -> str:
    """Mask secrets, strip tracebacks, and hide external absolute paths."""
    cleaned = _strip_traceback(text)
    cleaned = mask_secrets(cleaned, extra_secrets=extra_secrets)
    if not keep_paths:
        cleaned = _scrub_outside_paths(cleaned, workspace_root=workspace_root)
    return cleaned.strip()


def classify(exc_or_text: BaseException | str, *, context: str | None = None) -> str:
    """Map an exception or error text to a canonical ErrorSpec kind."""
    if isinstance(exc_or_text, str) and exc_or_text in ERROR_TABLE:
        return exc_or_text

    if isinstance(exc_or_text, KeyboardInterrupt):
        return "keyboard_interrupt"

    if context == "config" or isinstance(
        exc_or_text, (tomllib.TOMLDecodeError, json.JSONDecodeError)
    ):
        if isinstance(
            exc_or_text,
            (
                tomllib.TOMLDecodeError,
                json.JSONDecodeError,
                ValueError,
                OSError,
                UnicodeDecodeError,
            ),
        ):
            return "invalid_config"

    if isinstance(exc_or_text, OllamaModelNotFoundError | ModelNotFound):
        return "model_not_installed"
    if isinstance(exc_or_text, AuthError):
        return "api_key_invalid"
    if isinstance(exc_or_text, RateLimited):
        return "api_rate_limit"
    if isinstance(exc_or_text, ContextOverflow):
        return "context_too_large"
    if isinstance(exc_or_text, OllamaConnectionError | ProviderUnavailable):
        msg_lower = str(exc_or_text).lower()
        if "timed out" in msg_lower or "timeout" in msg_lower:
            return "provider_timeout"
        if "loading slowly" in msg_lower:
            return "model_loading_slowly"
        if "ollama" in msg_lower or "11434" in msg_lower:
            return "ollama_not_running"
        return (
            "provider_unavailable"
            if isinstance(exc_or_text, ProviderUnavailable)
            else "ollama_not_running"
        )
    if isinstance(exc_or_text, SessionCorruptionError | SessionNotFoundError):
        return "corrupt_session"
    if isinstance(exc_or_text, SchemaValidationError | ToolNotFoundError):
        return "tool_argument_error"
    if isinstance(exc_or_text, FileNotFoundError):
        return "file_not_found"
    if isinstance(exc_or_text, PermissionError):
        return "permission_denied"

    msg = str(exc_or_text).lower()
    if (
        "--offline" in msg
        or "--no-web" in msg
        or "offline mode" in msg
        or "disabled in offline" in msg
    ):
        return "offline_refusal"
    if "no api key" in msg or "api key" in msg or "401" in msg or "403" in msg or "auth" in msg:
        return "api_key_invalid"
    if "429" in msg or "rate limit" in msg or "rate-limit" in msg:
        return "api_rate_limit"
    if "cannot reach ollama" in msg or "ollama serve" in msg:
        return "ollama_not_running"
    if "not installed" in msg and "model" in msg:
        return "model_not_installed"
    if "loading slowly" in msg:
        return "model_loading_slowly"
    if "timed out" in msg or "timeout" in msg:
        return "provider_timeout"
    if "context" in msg and ("too large" in msg or "overflow" in msg or "window" in msg):
        return "context_too_large"
    if "malformed tool call" in msg:
        return "malformed_tool_call"
    if "denylist" in msg:
        return "command_denied_by_denylist"
    if "path confinement" in msg or "outside the workspace" in msg or "outside workspace" in msg:
        return "path_outside_workspace"
    if "permission denied" in msg or "blocked address" in msg:
        return "permission_denied"
    if "file not found" in msg:
        return "file_not_found"
    if "schema validation" in msg or "unknown tool" in msg:
        return "tool_argument_error"
    if "unknown command" in msg or "unknown slash command" in msg:
        return "unknown_slash_command"
    if "corrupt" in msg or "session" in msg and ("not found" in msg or "invalid" in msg):
        return "corrupt_session"
    if "config" in msg and ("invalid" in msg or "toml" in msg or "json" in msg):
        return "invalid_config"

    return "unexpected_error"


def get_exit_code(
    err_or_kind: BaseException | str,
    *,
    kind: str | None = None,
    context: str | None = None,
) -> int:
    """Return the exit code for an error or canonical kind."""
    resolved = kind or classify(err_or_kind, context=context)
    spec = ERROR_TABLE.get(resolved, ERROR_TABLE["unexpected_error"])
    return spec.exit_code


def _limit_lines(text: str, max_lines: int = 3) -> str:
    """Ensure user-facing text stays within 1-3 non-empty lines."""
    lines = [line.rstrip() for line in text.splitlines() if line.strip()]
    if len(lines) <= max_lines:
        return "\n".join(lines)
    return "\n".join(lines[:max_lines])


def format_user_error(
    err_or_kind: BaseException | str,
    *,
    kind: str | None = None,
    detail: str | None = None,
    context: str | None = None,
    workspace_root: Path | None = None,
    extra_secrets: Iterable[str] = (),
    keep_paths: bool = False,
) -> str:
    """Format a 1-3 line friendly error message for the user."""
    resolved = kind or classify(err_or_kind, context=context)
    spec = ERROR_TABLE.get(resolved, ERROR_TABLE["unexpected_error"])

    raw_detail = detail
    if raw_detail is None and not (
        isinstance(err_or_kind, str) and err_or_kind in ERROR_TABLE
    ):
        raw_text = str(err_or_kind).strip()
        if raw_text:
            raw_detail = raw_text

    if raw_detail:
        safe_detail = sanitize_message(
            raw_detail,
            workspace_root=workspace_root,
            extra_secrets=extra_secrets,
            keep_paths=keep_paths,
        )
        if safe_detail:
            # Append recovery hint from spec if not already present in safe_detail.
            spec_lines = [ln.strip() for ln in spec.user_message.splitlines() if ln.strip()]
            recovery = spec_lines[1] if len(spec_lines) > 1 else ""
            if recovery and recovery.lower() not in safe_detail.lower():
                if not (
                    resolved == "ollama_not_running" and "ollama serve" in safe_detail.lower()
                ):
                    return _limit_lines(f"{safe_detail}\n{recovery}", max_lines=3)
            return _limit_lines(safe_detail, max_lines=3)

    return _limit_lines(
        sanitize_message(
            spec.user_message,
            workspace_root=workspace_root,
            extra_secrets=extra_secrets,
            keep_paths=keep_paths,
        ),
        max_lines=3,
    )


def format_tool_error(
    err_or_kind: BaseException | str,
    *,
    kind: str | None = None,
    detail: str | None = None,
    context: str | None = None,
    workspace_root: Path | None = None,
    extra_secrets: Iterable[str] = (),
) -> str:
    """Format a concise, sanitized error message for tool output."""
    resolved = kind or classify(err_or_kind, context=context)
    spec = ERROR_TABLE.get(resolved, ERROR_TABLE["unexpected_error"])
    if detail:
        safe_detail = sanitize_message(
            detail, workspace_root=workspace_root, extra_secrets=extra_secrets
        )
        if safe_detail:
            return safe_detail
    return sanitize_message(
        spec.tool_message, workspace_root=workspace_root, extra_secrets=extra_secrets
    )
