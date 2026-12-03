"""Unit and integration tests for RunCommandTool (Session 2.9)."""

from __future__ import annotations

import os
import subprocess
import sys
import time
from pathlib import Path

from butter.core import Risk, ToolCall
from butter.permissions import NeedsAsk, PermissionEngine, WorkspaceGuard
from butter.session import AuditLogger
from butter.tools import RunCommandTool, ToolExecutor, ToolRegistry


def _is_pid_running(pid: int) -> bool:
    if sys.platform == "win32":
        res = subprocess.run(
            ["tasklist", "/FI", f"PID eq {pid}", "/NH"],
            capture_output=True,
            text=True,
            check=False,
        )
        return str(pid) in res.stdout
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


def test_run_command_metadata_and_preview(tmp_path: Path) -> None:
    guard = WorkspaceGuard(tmp_path)
    tool = RunCommandTool(guard=guard)
    assert tool.name == "run_command"
    assert tool.risk == Risk.EXEC
    assert tool.description != ""
    assert tool.description_short != ""
    assert tool.path_parameters == ()
    assert tool.max_output_chars == 6500

    prev = tool.preview({"command": "pytest -q", "timeout_seconds": 30})
    assert "pytest -q" in prev
    assert guard.root.as_posix() in prev
    assert "30s" in prev


def test_run_command_happy_nonzero_empty_and_tail_cap(tmp_path: Path) -> None:
    guard = WorkspaceGuard(tmp_path)
    tool = RunCommandTool(guard=guard)
    registry = ToolRegistry()
    registry.register(tool)

    executor = ToolExecutor(
        registry=registry,
        policy=PermissionEngine(mode="ask", allowed_command_prefixes=("python", "Write-Output")),
        guard=guard,
        prompt_fn=lambda _: "y",
    )

    # Empty command -> ok=False + hint
    res_empty = executor.run("run_command", {"command": "   "})
    assert res_empty.ok is False
    assert "Command must be non-empty" in res_empty.output
    assert "Hint: Provide a non-empty shell command" in res_empty.output

    # Happy path with no stdout -> returns Exit code: 0
    res_silent = executor.run("run_command", {"command": "$null = 1"})
    assert res_silent.ok is True
    assert res_silent.output == "Exit code: 0"

    # Happy path with output
    cmd_ok = (
        f'& "{sys.executable}" -c "print(12345)"'
        if sys.platform == "win32"
        else f'"{sys.executable}" -c "print(12345)"'
    )
    res_ok = executor.run("run_command", {"command": cmd_ok})
    assert res_ok.ok is True
    assert "Exit code: 0" in res_ok.output
    assert "12345" in res_ok.output

    # Non-zero exit code is returned, not treated as tool failure
    res_nz = tool.execute({"command": "exit 3"})
    assert res_nz.ok is True
    assert "Exit code: 3" in res_nz.output

    # > 6000 char output keeps tail
    cmd_big = (
        f'& "{sys.executable}" -c "print(\'A\'*7000 + \'TAIL_END\')"'
        if sys.platform == "win32"
        else f'"{sys.executable}" -c "print(\'A\'*7000 + \'TAIL_END\')"'
    )
    res_big = tool.execute({"command": cmd_big})
    assert res_big.ok is True
    assert "earlier chars truncated" in res_big.output
    assert "TAIL_END" in res_big.output


def test_run_command_timeout_kills_process_tree(tmp_path: Path) -> None:
    """Done when: timeout kills a sleeping command tree including child processes."""
    guard = WorkspaceGuard(tmp_path)
    tool = RunCommandTool(guard=guard)
    registry = ToolRegistry()
    registry.register(tool)

    pid_file = tmp_path / "child.pid"
    helper = tmp_path / "spawn_sleep.py"
    helper.write_text(
        "import subprocess, sys, time\n"
        "from pathlib import Path\n"
        f"p = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(30)'])\n"
        f"Path(r'{pid_file}').write_text(str(p.pid), encoding='utf-8')\n"
        "print('spawned', flush=True)\n"
        "time.sleep(30)\n",
        encoding="utf-8",
    )

    executor = ToolExecutor(
        registry=registry,
        policy=PermissionEngine(mode="ask"),
        guard=guard,
        prompt_fn=lambda _: "y",
    )

    cmd = (
        f'& "{sys.executable}" "{helper}"'
        if sys.platform == "win32"
        else f'"{sys.executable}" "{helper}"'
    )
    res = executor.run(
        ToolCall(
            id="c_to",
            name="run_command",
            arguments={"cmd": cmd, "timeout": "1"},
        )
    )

    assert res.ok is False
    assert "timed out after 1s" in res.output
    assert "process tree was killed" in res.output
    assert "Hint: Command exceeded timeout" in res.output

    # Give OS a brief moment to finalize process termination, then confirm child PID is dead
    if pid_file.exists():
        child_pid = int(pid_file.read_text(encoding="utf-8").strip())
        deadline = time.time() + 3.0
        while _is_pid_running(child_pid) and time.time() < deadline:
            time.sleep(0.1)
        assert not _is_pid_running(child_pid), f"Child process {child_pid} survived tree kill!"


def test_run_command_full_pipeline_prompt_and_audit_log(tmp_path: Path) -> None:
    guard = WorkspaceGuard(tmp_path)
    audit_logger = AuditLogger(workspace_root=tmp_path, session_id="shell_sess")
    tool = RunCommandTool(guard=guard)
    registry = ToolRegistry()
    registry.register(tool)

    seen: list[NeedsAsk] = []
    executor = ToolExecutor(
        registry=registry,
        policy=PermissionEngine(mode="ask"),
        guard=guard,
        prompt_fn=lambda ask: (seen.append(ask) or "y"),  # type: ignore[func-returns-value]
        audit_logger=audit_logger,
    )

    res = executor.run("run_command", {"command": "echo butter-shell-ok", "timeout_seconds": 15})
    assert res.ok is True
    assert "butter-shell-ok" in res.output
    assert len(seen) == 1
    assert "echo butter-shell-ok" in seen[0].preview
    assert "15s" in seen[0].preview
    assert '"tool": "run_command"' in audit_logger.jsonl_path.read_text(encoding="utf-8")
