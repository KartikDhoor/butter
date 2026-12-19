"""Pure-logic permission engine implementing Part 2 Section 7 & Part 3 Section 10.

Evaluates tool calls against hard blocks, permission modes (ask/plan/trusted/locked),
sensitive-file rules, network domain rules, standing command prefix rules, and
in-memory session grants without any terminal I/O.
"""

from __future__ import annotations

import fnmatch
import posixpath
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from pathlib import PurePosixPath
from typing import TYPE_CHECKING, Any, Literal
from urllib.parse import urlparse

from butter.core import Decision, Risk

if TYPE_CHECKING:
    from butter.tools.base import Tool
    from butter.tools.shell import CommandDenylist

PermissionMode = Literal["ask", "plan", "trusted", "locked"]
PromptChoice = Literal["y", "n", "a", "x"]

VALID_MODES: tuple[PermissionMode, ...] = ("ask", "plan", "trusted", "locked")

DEFAULT_SENSITIVE_PATTERNS: tuple[str, ...] = (
    ".env",
    ".env.*",
    "*.pem",
    "*.key",
    "*.p12",
    "*.pfx",
    "id_rsa*",
    "id_ed25519*",
    "id_ecdsa*",
    ".git/config",
    "*/.git/config",
    ".butter/config*",
    ".npmrc",
    ".pypirc",
    ".netrc",
)

_PATH_ARG_KEYS: frozenset[str] = frozenset(
    {
        "path",
        "filepath",
        "file",
        "dir",
        "directory",
        "target",
        "source",
        "dest",
        "destination",
    }
)


@dataclass(frozen=True)
class Grant:
    """In-memory session grant for a tool (or domain for fetch_url)."""

    tool_name: str
    domain: str | None = None


@dataclass(frozen=True)
class NeedsAsk:
    """Returned by PermissionEngine when human confirmation is required."""

    tool_name: str
    risk: Risk
    preview: str
    options: tuple[str, ...] = ("y", "n", "a", "e", "x")
    warning: str | None = None
    domain: str | None = None


@dataclass(frozen=True)
class PermissionContext:
    """Optional contextual signals computed before or alongside permission evaluation."""

    denylist_reason: str | None = None
    path_outside_workspace: str | None = None
    blocked_address: str | None = None
    sensitive_paths: tuple[str, ...] = ()


def _extract_candidate_paths(tool: Tool, args: dict[str, Any]) -> list[str]:
    """Extract path-like string arguments from a tool call."""
    declared = set(getattr(tool, "path_parameters", ()))
    keys = _PATH_ARG_KEYS | declared
    paths: list[str] = []
    for key, val in args.items():
        if key in keys:
            if isinstance(val, str) and val:
                paths.append(val)
            elif isinstance(val, list):
                for item in val:
                    if isinstance(item, str) and item:
                        paths.append(item)
    return paths


def is_sensitive_path(
    path_str: str,
    patterns: Sequence[str] = DEFAULT_SENSITIVE_PATTERNS,
) -> bool:
    """Check whether a path or its basename matches any sensitive-file glob."""
    raw = path_str.replace("\\", "/")
    normalized = posixpath.normpath(raw).lower()
    basename = PurePosixPath(normalized).name
    for pat in patterns:
        pat_low = pat.lower()
        if fnmatch.fnmatch(normalized, pat_low) or fnmatch.fnmatch(basename, pat_low):
            return True
    return False


def _extract_domain(url: str) -> str | None:
    """Extract normalized lowercase hostname from a URL, or None if invalid."""
    parsed = urlparse(url.strip())
    if parsed.hostname:
        return parsed.hostname.lower()
    return None


def _build_preview(tool: Tool, args: dict[str, Any]) -> str:
    """Render a concise human-readable preview of what the tool call will do."""
    if hasattr(tool, "preview") and callable(tool.preview):
        return str(tool.preview(args))
    arg_summary = ", ".join(f"{k}={v!r}" for k, v in sorted(args.items()))
    return f"{tool.name}({arg_summary})"


class PermissionEngine:
    """Pure-logic permission engine (Part 3 Section 10)."""

    def __init__(
        self,
        mode: PermissionMode = "ask",
        allowed_command_prefixes: Sequence[str] = (),
        sensitive_patterns: Sequence[str] = DEFAULT_SENSITIVE_PATTERNS,
        block_sensitive_files: bool = True,
        command_denylist: CommandDenylist | None = None,
    ) -> None:
        from butter.tools.shell import CommandDenylist as _CommandDenylist

        self.set_mode(mode)
        self.allowed_command_prefixes: tuple[str, ...] = tuple(
            p.strip() for p in allowed_command_prefixes if p.strip()
        )
        self.sensitive_patterns: tuple[str, ...] = tuple(sensitive_patterns)
        self.block_sensitive_files: bool = block_sensitive_files
        self.command_denylist: CommandDenylist = command_denylist or _CommandDenylist()
        self.grants: dict[str, Grant] = {}
        self.domain_grants: set[str] = set()

    def set_mode(self, mode: PermissionMode) -> None:
        """Switch the active session permission mode."""
        if mode not in VALID_MODES:
            raise ValueError(f"Invalid permission mode '{mode}'. Expected one of {VALID_MODES}.")
        self.mode = mode

    def clear_grants(self) -> None:
        """Clear all in-memory session grants."""
        self.grants.clear()
        self.domain_grants.clear()

    def filter_tools(self, tools: Iterable[Tool]) -> list[Tool]:
        """Return tools permitted for exposure to the model in the current mode."""
        tool_list = list(tools)
        if self.mode == "plan":
            return [t for t in tool_list if t.risk == Risk.READ]
        return tool_list

    def decide(
        self,
        tool: Tool,
        args: dict[str, Any],
        ctx: PermissionContext | None = None,
    ) -> Decision | NeedsAsk:
        """Evaluate permission for a tool call using first-match-wins order."""
        context = ctx or PermissionContext()
        preview = _build_preview(tool, args)

        # 1. Hard blocks (no prompt)
        if context.path_outside_workspace:
            return Decision(
                allowed=False,
                reason=f"Blocked: path outside workspace ({context.path_outside_workspace})",
            )
        if context.denylist_reason:
            return Decision(
                allowed=False,
                reason=f"Blocked by denylist: {context.denylist_reason}",
            )
        if tool.risk == Risk.EXEC:
            deny_hit = self.command_denylist.check(str(args.get("command", "")))
            if deny_hit is not None:
                return Decision(
                    allowed=False,
                    reason=f"Blocked by denylist: {deny_hit}",
                )
        if context.blocked_address:
            return Decision(
                allowed=False,
                reason=f"Blocked address: {context.blocked_address}",
            )
        if tool.risk == Risk.NETWORK:
            from butter.tools.net_guard import blocked_url_reason

            url_value = args.get("url")
            if isinstance(url_value, str):
                url_reason = blocked_url_reason(url_value)
                if url_reason is not None:
                    return Decision(
                        allowed=False,
                        reason=f"Blocked address: {url_reason}",
                    )

        # 2. Mode filter (plan mode blocks all non-read tools)
        if self.mode == "plan" and tool.risk != Risk.READ:
            return Decision(
                allowed=False,
                reason=(
                    f"Blocked in plan mode: '{tool.name}' ({tool.risk.value}) is not read-only"
                ),
            )

        # 3. Sensitive-file check (force prompt with warning regardless of grants/mode)
        if self.block_sensitive_files:
            sensitive_hits = list(context.sensitive_paths)
            for candidate in _extract_candidate_paths(tool, args):
                if is_sensitive_path(candidate, self.sensitive_patterns):
                    sensitive_hits.append(candidate)
            if sensitive_hits:
                return NeedsAsk(
                    tool_name=tool.name,
                    risk=tool.risk,
                    preview=preview,
                    options=("y", "n", "e", "x"),
                    warning=(
                        f"Sensitive file access requires explicit approval: {sensitive_hits[0]}"
                    ),
                )

        # 4. Network rule (always prompt; per-domain grants allowed for fetch_url only)
        if tool.risk == Risk.NETWORK:
            url_val = args.get("url")
            domain = _extract_domain(url_val) if isinstance(url_val, str) else None
            if tool.name == "fetch_url" and domain and domain in self.domain_grants:
                return Decision(
                    allowed=True,
                    reason=f"session-grant: domain '{domain}' allowed for fetch_url",
                )
            options: tuple[str, ...] = (
                ("y", "n", "a", "e", "x")
                if tool.name == "fetch_url" and domain
                else ("y", "n", "e", "x")
            )
            return NeedsAsk(
                tool_name=tool.name,
                risk=tool.risk,
                preview=preview,
                options=options,
                domain=domain,
            )

        # 5. Standing config rules (allowed_command_prefixes for exec/run_command)
        if tool.risk == Risk.EXEC and self.allowed_command_prefixes:
            command_str = str(args.get("command", "")).strip()
            for prefix in self.allowed_command_prefixes:
                if command_str == prefix or command_str.startswith(prefix + " "):
                    return Decision(
                        allowed=True,
                        reason=f"standing-rule: matches allowed prefix '{prefix}'",
                    )

        # 6. Session grants (user previously chose [a] for this tool)
        if tool.name in self.grants:
            return Decision(
                allowed=True,
                reason=f"session-grant: '{tool.name}' always allowed for session",
            )

        # 7. Mode defaults
        if self.mode == "locked":
            return NeedsAsk(
                tool_name=tool.name,
                risk=tool.risk,
                preview=preview,
                options=("y", "n", "a", "e", "x"),
            )

        if tool.risk == Risk.READ:
            return Decision(
                allowed=True,
                reason=f"mode-default ({self.mode}): read tool auto-allowed",
            )

        if self.mode == "trusted" and tool.risk == Risk.WRITE:
            return Decision(
                allowed=True,
                reason="mode-default (trusted): write tool auto-allowed",
            )

        return NeedsAsk(
            tool_name=tool.name,
            risk=tool.risk,
            preview=preview,
            options=("y", "n", "a", "e", "x"),
        )

    def record(
        self,
        choice: PromptChoice,
        tool: Tool,
        domain: str | None = None,
    ) -> Decision:
        """Record a user's prompt choice and return the resulting Decision."""
        if choice == "y":
            return Decision(allowed=True, reason="user-allowed: once")
        if choice == "n":
            return Decision(allowed=False, reason="user-denied")
        if choice == "x":
            return Decision(allowed=False, reason="user-denied: stop task", stop_task=True)
        if choice == "a":
            if tool.risk == Risk.NETWORK:
                if tool.name == "fetch_url" and domain:
                    self.domain_grants.add(domain)
                    return Decision(
                        allowed=True,
                        reason=f"user-allowed: always for domain '{domain}'",
                        remember=True,
                    )
                return Decision(
                    allowed=True,
                    reason="user-allowed: once (blanket network grant not permitted)",
                    remember=False,
                )
            self.grants[tool.name] = Grant(tool_name=tool.name)
            return Decision(
                allowed=True,
                reason=f"user-allowed: always for '{tool.name}'",
                remember=True,
            )
        raise ValueError(f"Invalid prompt choice '{choice}'.")
