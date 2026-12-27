"""Workspace active-plan concurrency lock (Session 8.17)."""

from __future__ import annotations

import json
import os
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

PLAN_LOCK_FILENAME = "planner.lock"


@dataclass(frozen=True)
class PlanLockInfo:
    """Metadata stored in `.butter/planner.lock`."""

    pid: int
    task_id: str
    started_at: str


def plan_lock_path(workspace_root: Path) -> Path:
    """Return `.butter/planner.lock` under `workspace_root`."""
    return Path(workspace_root) / ".butter" / PLAN_LOCK_FILENAME


def read_plan_lock(workspace_root: Path) -> PlanLockInfo | None:
    """Read the active plan lock if present and valid."""
    path = plan_lock_path(workspace_root)
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    if not isinstance(data, dict):
        return None
    try:
        return PlanLockInfo(
            pid=int(data.get("pid", 0)),
            task_id=str(data.get("task_id", "")),
            started_at=str(data.get("started_at", "")),
        )
    except (TypeError, ValueError):
        return None


def acquire_plan_lock(
    workspace_root: Path, task_id: str, *, pid: int | None = None
) -> tuple[bool, str]:
    """Acquire `.butter/planner.lock`; warn and refuse if another plan is active."""
    existing = read_plan_lock(workspace_root)
    if existing is not None and existing.task_id and existing.task_id != task_id:
        return (
            False,
            f"[planner] Another active plan ({existing.task_id}, pid={existing.pid}) "
            "holds the workspace lock; finish or abort it first.",
        )
    path = plan_lock_path(workspace_root)
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "pid": os.getpid() if pid is None else int(pid),
        "task_id": task_id,
        "started_at": datetime.now(timezone.utc).isoformat(),
    }
    path.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    return True, ""


def release_plan_lock(workspace_root: Path, *, task_id: str | None = None) -> None:
    """Release `.butter/planner.lock` if owned by `task_id` (or unconditionally)."""
    path = plan_lock_path(workspace_root)
    if not path.is_file():
        return
    if task_id is not None:
        existing = read_plan_lock(workspace_root)
        if existing is not None and existing.task_id and existing.task_id != task_id:
            return
    try:
        path.unlink()
    except OSError:
        pass
