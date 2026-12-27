"""Tests for Phase 8 Session 8.17: crash/interruption, cancel, resume, undo, lock."""

from __future__ import annotations

import hashlib
import io
import threading
from pathlib import Path
from types import SimpleNamespace

from butter.permissions.guard import WorkspaceGuard
from butter.planner.approval import load_plan, save_plan
from butter.planner.executor import PlannedTaskExecutor
from butter.planner.lock import acquire_plan_lock, read_plan_lock, release_plan_lock
from butter.planner.schema import Plan, PlanUnit
from butter.tools.backups import BackupStore
from butter.tools.plan_state import TaskChecklist


def _tree_hashes(root: Path) -> dict[str, str]:
    out: dict[str, str] = {}
    for path in sorted(root.rglob("*")):
        if path.is_file() and ".butter" not in path.parts:
            rel = path.relative_to(root).as_posix()
            out[rel] = hashlib.sha256(path.read_bytes()).hexdigest()
    return out


def test_five_interruption_points_and_resume(tmp_path: Path) -> None:
    ws = tmp_path / "ws"
    ws.mkdir()
    for i in range(1, 4):
        (ws / f"f{i}.py").write_text(f"v = {i}\n", encoding="utf-8")

    plan = Plan(
        task="three units",
        context_notes="",
        units=(
            PlanUnit(id="u1", type="code", files=("f1.py",), description="edit f1"),
            PlanUnit(
                id="u2", type="code", files=("f2.py",), description="edit f2",
                depends_on=("u1",),
            ),
            PlanUnit(
                id="u3", type="code", files=("f3.py",), description="edit f3",
                depends_on=("u2",),
            ),
        ),
    )
    save_plan(ws, plan, "plan-int-1")
    loaded = load_plan(ws, "plan-int-1", WorkspaceGuard(ws))
    assert loaded.task == plan.task

    # Interrupt mid-unit (unit 2 raises KeyboardInterrupt)
    checklist = TaskChecklist(ws)
    calls: list[str] = []

    class _InterruptAgent:
        workspace_root = ws
        config = SimpleNamespace(context_window_tokens=8192)
        backup_store = None
        audit_logger = None

        def __init__(self) -> None:
            self.checklist = checklist

        def run(
            self,
            prompt,
            *,
            reset=False,
            cancel_event=None,
            task_id=None,
            unit_id=None,
            manage_plan_lifecycle=True,
        ):
            del prompt, reset, cancel_event, task_id, manage_plan_lifecycle
            calls.append(unit_id)
            if unit_id == "u2":
                raise KeyboardInterrupt()
            return SimpleNamespace(finish_reason="done", turns=1, tool_calls_count=1, text="")

    res1 = PlannedTaskExecutor(_InterruptAgent(), review_mode="off", output=io.StringIO()).execute(
        loaded, task_id="plan-int-1"
    )
    assert res1.status == "cancelled"
    assert [u.unit_id for u in res1.unit_results] == ["u1", "u2"]
    assert res1.unit_results[1].status == "cancelled"

    # Resume skipping completed unit u1
    calls.clear()

    class _ResumeAgent(_InterruptAgent):
        def run(
            self,
            prompt,
            *,
            reset=False,
            cancel_event=None,
            task_id=None,
            unit_id=None,
            manage_plan_lifecycle=True,
        ):
            del prompt, reset, cancel_event, task_id, manage_plan_lifecycle
            calls.append(unit_id)
            return SimpleNamespace(finish_reason="done", turns=1, tool_calls_count=1, text="")

    res2 = PlannedTaskExecutor(_ResumeAgent(), review_mode="off", output=io.StringIO()).execute(
        loaded, task_id="plan-int-1", completed_units={"u1"}
    )
    assert res2.status == "done"
    assert calls == ["u2", "u3"]

    # Cancel event before unit 1
    ev = threading.Event()
    ev.set()
    res_cancel = PlannedTaskExecutor(
        _ResumeAgent(), review_mode="off", output=io.StringIO()
    ).execute(
        loaded, task_id="plan-int-2", cancel_event=ev
    )
    assert res_cancel.status == "cancelled"
    assert res_cancel.unit_results[0].status == "cancelled"


def test_five_unit_undo_task_restores_original_tree_hash(tmp_path: Path) -> None:
    ws = tmp_path / "ws"
    ws.mkdir()
    for i in range(1, 5):
        (ws / f"mod{i}.py").write_text(f"orig = {i}\n", encoding="utf-8")
    before_hashes = _tree_hashes(ws)

    store = BackupStore(ws)
    task_id = "plan-undo-5"
    for i in range(1, 5):
        target = ws / f"mod{i}.py"
        store.create_backup(target, task_id=task_id)
        target.write_text(f"modified = {i}\n", encoding="utf-8")
    # Unit 5 creates a new file
    created = ws / "new_file.py"
    store.create_backup(created, task_id=task_id)
    created.write_text("created = True\n", encoding="utf-8")

    assert _tree_hashes(ws) != before_hashes
    restored_entries, skipped = store.restore_task(task_id)
    assert len(restored_entries) == 5
    assert skipped == []
    assert _tree_hashes(ws) == before_hashes


def test_workspace_concurrency_plan_lock(tmp_path: Path) -> None:
    ws = tmp_path / "ws"
    ws.mkdir()
    ok1, msg1 = acquire_plan_lock(ws, "plan-a", pid=1111)
    assert ok1 is True and msg1 == ""
    info = read_plan_lock(ws)
    assert info is not None and info.task_id == "plan-a"

    ok2, msg2 = acquire_plan_lock(ws, "plan-b", pid=2222)
    assert ok2 is False
    assert "plan-a" in msg2

    # Different task cannot release plan-a's lock
    release_plan_lock(ws, task_id="plan-b")
    assert read_plan_lock(ws) is not None

    # Owner releases cleanly
    release_plan_lock(ws, task_id="plan-a")
    assert read_plan_lock(ws) is None
