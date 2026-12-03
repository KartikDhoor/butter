"""Shell execution tool (`run_command`) with timeout and process-tree kill.

Per Part 2 Section 6.2 (T6: run_command) & Part 3 Section 8.6:
- Declares Risk.EXEC, full + short descriptions, and 6,000-char tail output cap
- Runs in workspace root via PowerShell on Windows (bash/sh elsewhere)
- Permission prompt preview shows FULL command text, working directory, and timeout
- Enforces timeout (default 60s, max 300s) and kills the entire process tree on expiry.
"""

from __future__ import annotations

import os
import signal
import subprocess
import sys
from typing import Any

from butter.core import Risk, ToolResult
from butter.permissions.guard import WorkspaceGuard
from butter.tools.base import Tool

DEFAULT_TIMEOUT_SECONDS = 60
MAX_TIMEOUT_SECONDS = 300
TAIL_OUTPUT_CHARS = 6000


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
        "Use for tests, git status, installing packages. "
        "Never use for reading files (use read_file)."
    )
    description_short = "Run a shell command in the workspace."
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

    def __init__(self, guard: WorkspaceGuard) -> None:
        self.guard = guard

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
            return [
                "powershell.exe",
                "-NoProfile",
                "-NonInteractive",
                "-Command",
                command,
            ]
        return ["bash", "-lc", command]

    def execute(self, args: dict[str, Any], context: Any = None) -> ToolResult:
        """Run command in workspace root, capturing merged stdout/stderr."""
        command = str(args["command"])
        if not command.strip():
            return ToolResult(ok=False, output="Command must be non-empty.")

        raw_timeout = args.get("timeout_seconds", DEFAULT_TIMEOUT_SECONDS)
        timeout = max(1, min(int(raw_timeout), MAX_TIMEOUT_SECONDS))
        argv = self._build_shell_argv(command)

        popen_kwargs: dict[str, Any] = {
            "cwd": str(self.guard.root),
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
            tail = _tail_text(partial.strip())
            msg = f"Command timed out after {timeout}s and process tree was killed."
            if tail:
                msg = f"{msg}\n{tail}"
            return ToolResult(ok=False, output=msg)

        output_tail = _tail_text((stdout_data or "").rstrip())
        if output_tail:
            return ToolResult(
                ok=True,
                output=f"Exit code: {proc.returncode}\n{output_tail}",
            )
        return ToolResult(ok=True, output=f"Exit code: {proc.returncode}")
