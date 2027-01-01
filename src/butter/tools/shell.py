"""Shell execution tool (`run_command`) with timeout and process-tree kill.

Per Part 2 Section 6.2 (T6: run_command) & Part 3 Section 8.6:
- Declares Risk.EXEC, full + short descriptions, and 6,000-char tail output cap
- Runs in workspace root via PowerShell on Windows (bash/sh elsewhere)
- Permission prompt preview shows FULL command text, working directory, and timeout
- Enforces timeout (default 60s, max 300s) and kills the entire process tree on expiry.
"""

from __future__ import annotations

import ntpath
import os
import posixpath
import re
import signal
import subprocess
import sys
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

from butter.core import Risk, ToolResult
from butter.permissions.guard import WorkspaceGuard
from butter.tools.base import Tool

DEFAULT_TIMEOUT_SECONDS = 60
MAX_TIMEOUT_SECONDS = 300
TAIL_OUTPUT_CHARS = 6000
_ANSI_ESCAPE_RE = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]")


def _strip_ansi(text: str) -> str:
    return _ANSI_ESCAPE_RE.sub("", text)


def _normalize_powershell_chaining(command: str) -> str:
    """Convert unquoted ``&&`` to PowerShell 5.1-safe conditional chaining."""
    out: list[str] = []
    in_single = False
    in_double = False
    i = 0
    n = len(command)
    while i < n:
        ch = command[i]
        if ch == "'" and not in_double:
            in_single = not in_single
            out.append(ch)
            i += 1
        elif ch == '"' and not in_single:
            in_double = not in_double
            out.append(ch)
            i += 1
        elif not in_single and not in_double and command[i : i + 2] == "&&":
            out.append("; if (-not $?) { exit 1 }; ")
            i += 2
        else:
            out.append(ch)
            i += 1
    return "".join(out)


@dataclass(frozen=True)
class DenylistRule:
    """A single command denylist rule."""

    category: str
    pattern: re.Pattern[str]
    description: str


BUILTIN_DENYLIST_RULES: tuple[DenylistRule, ...] = (
    # 1. Destructive deletes of roots / home / system paths
    DenylistRule(
        category="destructive-delete",
        pattern=re.compile(
            r"(?i)\brm\b(?=[^\n;|&]*(?:-[a-z]*[rf][a-z]*\b|--recursive|--force))[^\n;|&]*\s+"
            r"(?:/(?:\*|\s|$)|~/?(?:\s|$)|\$HOME\b|/(?:etc|usr|bin|sbin|var|boot|lib)\b|[A-Za-z]:[/\\](?:\*|\s|$))"
        ),
        description="Destructive recursive/forced rm targeting root, home, or system directory",
    ),
    DenylistRule(
        category="destructive-delete",
        pattern=re.compile(
            r"(?i)\b(?:Remove-Item|ri|del|erase|rmdir|rd)\b"
            r"(?=[^\n;|&]*(?:-Recurse|-Force|/s\b))[^\n;|&]*\s+"
            r"(?:[A-Za-z]:[/\\](?:Windows|Program Files|Users)?(?:\*|\s|$)|"
            r"~/?(?:\s|$)|\$HOME\b|\$env:USERPROFILE\b)"
        ),
        description="Destructive recursive delete targeting drive root, home, or system path",
    ),
    # 2. Disk / partition / formatting tools
    DenylistRule(
        category="disk-format",
        pattern=re.compile(
            r"(?i)(?:^|[;&|]\s*)(?:format\s+[A-Za-z]:|Format-Volume\b|Clear-Disk\b|Initialize-Disk\b|"
            r"diskpart\b|fdisk\b|mkfs(?:\.[A-Za-z0-9]+)?\b|dd\b[^\n;|&]*\bof=/dev/)"
        ),
        description="Disk formatting, partitioning, or raw block-device write command",
    ),
    # 3. Registry bulk edits (Windows)
    DenylistRule(
        category="registry-edit",
        pattern=re.compile(
            r"(?i)(?:\breg\s+(?:delete|import|restore)\b|\b(?:Remove-Item|Clear-Item|Remove-ItemProperty)\b[^\n;|&]*\bHK(?:LM|CU|CR|U|CC):)"
        ),
        description="Destructive Windows registry modification",
    ),
    # 4. Shutdown / restart
    DenylistRule(
        category="system-power",
        pattern=re.compile(
            r"(?i)(?:^|[;&|]\s*)(?:shutdown\b|Restart-Computer\b|Stop-Computer\b|reboot\b|halt\b|poweroff\b|init\s+[06]\b)"
        ),
        description="System shutdown or reboot command",
    ),
    # 5. Pipe-to-shell remote execution
    DenylistRule(
        category="pipe-to-shell",
        pattern=re.compile(
            r"(?i)\b(?:curl|wget|iwr|Invoke-WebRequest|irm|Invoke-RestMethod)\b[^\n|]*\|\s*(?:sh|bash|zsh|pwsh|powershell|iex|Invoke-Expression)\b"
        ),
        description="Pipe-to-shell remote code execution pattern",
    ),
    # 6. Credential exfiltration patterns
    DenylistRule(
        category="credential-exfil",
        pattern=re.compile(
            r"(?i)(?:\b(?:curl|wget|Invoke-WebRequest|Invoke-RestMethod|iwr|irm|nc|ncat|scp)\b[^\n;|&]*"
            r"(?:\.env\b|id_rsa|id_ed25519|\.pem\b|\.key\b|\.git/config|/etc/shadow)|"
            r"(?:\.env\b|id_rsa|id_ed25519)\b[^\n|]*\|\s*(?:nc|ncat|curl|wget)\b)"
        ),
        description="Potential credential or sensitive-file network exfiltration",
    ),
    # 9. Writes to user-owned memory files or derived index.db (Sessions 4.9, 7.3)
    DenylistRule(
        category="memory-file",
        pattern=re.compile(
            r"(?i)(?:(?:>>?|\btee\b|\bcp\b|\bmv\b|\brm\b|\bdel\b|\berase\b|\bcopy\b|"
            r"\bSet-Content\b|\bAdd-Content\b|\bOut-File\b|\bsed\s+-i\b)[^\n;|&]*"
            r"(?:\bmemory\.md\b|\.butter[/\\]memory\b|\.butter[/\\]index\.db\b)|"
            r"(?:\bmemory\.md\b|\.butter[/\\]memory\b|\.butter[/\\]index\.db\b)[^\n;|&]*(?:>>?|\|))"
        ),
        description=(
            "Write to project memory files or index.db, "
            "which only /remember or the memory tool may change"
        ),
    ),
)


_PS_ENV_RE = re.compile(r"\$env:([A-Za-z_][A-Za-z0-9_]*)", re.IGNORECASE)
_WIN_ENV_RE = re.compile(r"%([A-Za-z_][A-Za-z0-9_]*)%")


def _expand_env_vars(text: str) -> str:
    """Expand %VAR% and $env:VAR references using current process environment."""
    env_ci = {k.upper(): v for k, v in os.environ.items()}
    text = _PS_ENV_RE.sub(lambda m: env_ci.get(m.group(1).upper(), m.group(0)), text)
    text = _WIN_ENV_RE.sub(lambda m: env_ci.get(m.group(1).upper(), m.group(0)), text)
    return text


def _normalize_path_token(token: str) -> str:
    """Normalize dot-segments in path-like tokens so traversal tricks hit denylist rules."""
    if ".." not in token or ("/" not in token and "\\" not in token):
        return token
    quote = ""
    inner = token
    if len(inner) >= 2 and inner[0] == inner[-1] and inner[0] in ('"', "'"):
        quote = inner[0]
        inner = inner[1:-1]
    if ":" in inner or "\\" in inner:
        norm = ntpath.normpath(inner)
    else:
        norm = posixpath.normpath(inner)
    return f"{quote}{norm}{quote}" if quote else norm


def normalize_command(command: str) -> str:
    """Collapse whitespace, expand env vars, and normalize path dot-segments."""
    collapsed = " ".join(command.split())
    expanded = _expand_env_vars(collapsed)
    return " ".join(_normalize_path_token(tok) for tok in expanded.split(" "))


class CommandDenylist:
    """Pattern-based command denylist with non-removable built-in rules."""

    def __init__(self, extra_patterns: Sequence[str] = ()) -> None:
        custom_rules = tuple(
            DenylistRule(
                category="custom-denylist",
                pattern=re.compile(pat, re.IGNORECASE),
                description=f"Matched custom denylist pattern '{pat}'",
            )
            for pat in extra_patterns
            if pat.strip()
        )
        self.rules: tuple[DenylistRule, ...] = BUILTIN_DENYLIST_RULES + custom_rules

    def check(self, command: str) -> str | None:
        """Return a block reason if command matches any denylist rule, else None."""
        collapsed = " ".join(command.split())
        if not collapsed:
            return None
        normalized = normalize_command(command)
        candidates = (collapsed,) if normalized == collapsed else (collapsed, normalized)
        for candidate in candidates:
            for rule in self.rules:
                if rule.pattern.search(candidate):
                    return f"[{rule.category}] {rule.description}"
        return None


def _kill_process_tree(proc: subprocess.Popen[str]) -> None:
    """Terminate a process and all of its child processes."""
    if sys.platform == "win32":
        subprocess.run(
            ["taskkill", "/F", "/T", "/PID", str(proc.pid)],
            capture_output=True,
            check=False,
        )
        try:
            proc.kill()
        except OSError:
            pass
    else:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except OSError:
            try:
                proc.kill()
            except OSError:
                pass
    try:
        proc.wait(timeout=5)
    except subprocess.TimeoutExpired:
        pass


def _tail_text(text: str, max_chars: int = TAIL_OUTPUT_CHARS) -> str:
    """Return the last `max_chars` characters of text with a truncation marker."""
    if len(text) <= max_chars:
        return text
    omitted = len(text) - max_chars
    return f"... [{omitted} earlier chars truncated]\n{text[-max_chars:]}"


class RunCommandTool(Tool):
    """Execute a shell command inside the workspace root with timeout protection."""

    name = "run_command"
    description = (
        "Run a shell command in the workspace and return its output. "
        "On Windows this runs in PowerShell 5.1: separate commands with ';' "
        "(never '&&' or '&') and avoid interactive prompts or long-running servers. "
        "Use for tests, git status, installing packages. "
        "Never use for reading files (use read_file)."
    )
    description_short = (
        "Run a shell command (Windows PowerShell 5.1: use ';' not '&&'; non-interactive)."
    )
    risk = Risk.EXEC
    path_parameters = ()
    max_output_chars = 6500
    parameters = {
        "type": "object",
        "properties": {
            "command": {
                "type": "string",
                "description": "Shell command to execute in the workspace root.",
            },
            "timeout_seconds": {
                "type": "integer",
                "default": DEFAULT_TIMEOUT_SECONDS,
                "minimum": 1,
                "maximum": MAX_TIMEOUT_SECONDS,
                "description": "Timeout in seconds (default 60, max 300).",
            },
        },
        "required": ["command"],
    }

    def __init__(
        self,
        guard: WorkspaceGuard,
        denylist: CommandDenylist | None = None,
    ) -> None:
        self.guard = guard
        self.denylist = denylist or CommandDenylist()

    def preview(self, args: dict[str, Any]) -> str:
        """Show the FULL command text, working directory, and timeout at permission prompt."""
        command = str(args.get("command", ""))
        timeout = args.get("timeout_seconds", DEFAULT_TIMEOUT_SECONDS)
        return (
            f"run_command:\n"
            f"  command: {command}\n"
            f"  cwd:     {self.guard.root.as_posix()}\n"
            f"  timeout: {timeout}s"
        )

    def _build_shell_argv(self, command: str) -> list[str]:
        if sys.platform == "win32":
            normalized = _normalize_powershell_chaining(command)
            return [
                "powershell.exe",
                "-NoProfile",
                "-NonInteractive",
                "-Command",
                normalized,
            ]
        return ["bash", "-lc", command]

    def execute(self, args: dict[str, Any], context: Any = None) -> ToolResult:
        """Run command in workspace root, capturing merged stdout/stderr."""
        command = str(args["command"])
        if not command.strip():
            return ToolResult(ok=False, output="Command must be non-empty.")

        cmd_stripped = command.lstrip().lower()
        if cmd_stripped == "butter" or cmd_stripped.startswith(("butter ", "butter\t")):
            return ToolResult(
                ok=False,
                output=(
                    "Do not run 'butter' CLI commands from run_command; "
                    "use the workspace tools directly."
                ),
            )

        deny_reason = self.denylist.check(command)
        if deny_reason is not None:
            return ToolResult(ok=False, output=f"Blocked by denylist: {deny_reason}")

        raw_timeout = args.get("timeout_seconds", DEFAULT_TIMEOUT_SECONDS)
        timeout = max(1, min(int(raw_timeout), MAX_TIMEOUT_SECONDS))
        argv = self._build_shell_argv(command)

        popen_kwargs: dict[str, Any] = {
            "cwd": str(self.guard.root),
            "stdin": subprocess.DEVNULL,
            "stdout": subprocess.PIPE,
            "stderr": subprocess.STDOUT,
            "text": True,
            "encoding": "utf-8",
            "errors": "replace",
        }
        if sys.platform != "win32":
            popen_kwargs["start_new_session"] = True

        proc = subprocess.Popen(argv, **popen_kwargs)
        try:
            stdout_data, _ = proc.communicate(timeout=timeout)
        except subprocess.TimeoutExpired as exc:
            _kill_process_tree(proc)
            partial = exc.stdout if isinstance(exc.stdout, str) else ""
            tail = _tail_text(_strip_ansi(partial).strip())
            msg = f"Command timed out after {timeout}s and process tree was killed."
            if tail:
                msg = f"{msg}\n{tail}"
            return ToolResult(ok=False, output=msg)

        output_tail = _tail_text(_strip_ansi(stdout_data or "").rstrip())
        if output_tail:
            return ToolResult(
                ok=True,
                output=f"Exit code: {proc.returncode}\n{output_tail}",
            )
        return ToolResult(ok=True, output=f"Exit code: {proc.returncode}")
