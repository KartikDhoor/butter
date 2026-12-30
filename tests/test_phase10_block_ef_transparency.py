"""Tests for Phase 10 Blocks 10E & 10F: tool recovery hints, runs/report, SSE buffer."""

from __future__ import annotations

import json
import urllib.request
from pathlib import Path
from threading import Thread
from types import SimpleNamespace

from butter.permissions.engine import PermissionEngine
from butter.permissions.guard import WorkspaceGuard
from butter.serve import ServeState, create_serve_server
from butter.tools.executor import ToolExecutor
from butter.tools.read_tools import ListFilesTool, ReadFileTool
from butter.tools.registry import ToolRegistry
from butter.ui.events import EventBus


class _FakeAgent:
    def __init__(self, workspace_root: Path) -> None:
        self.workspace_root = workspace_root
        self.config = SimpleNamespace(context_window_tokens=8192)
        self.provider = SimpleNamespace(name="ollama", model="qwen2.5-coder:3b")
        self.messages = []
        self.event_bus = EventBus()
        self.executor = ToolExecutor(
            registry=ToolRegistry(),
            policy=PermissionEngine(mode="ask"),
            guard=WorkspaceGuard(workspace_root),
        )


def test_small_model_read_list_recovery_hints(tmp_path: Path) -> None:
    (tmp_path / "calc.py").write_text("x = 1\n", encoding="utf-8")
    (tmp_path / "pkg").mkdir()

    guard = WorkspaceGuard(tmp_path)
    lf = ListFilesTool(guard=guard)
    rf = ReadFileTool(guard=guard)

    res_lf = lf.execute({"path": "calc.py"})
    assert res_lf.ok is False
    assert "read_file" in res_lf.output

    res_rf = rf.execute({"path": "pkg"})
    assert res_rf.ok is False
    assert "list_files" in res_rf.output


def test_serve_runs_report_and_ring_buffer(tmp_path: Path) -> None:
    run_dir = tmp_path / ".butter" / "runs" / "20261230_120000"
    run_dir.mkdir(parents=True)
    (run_dir / "plan.json").write_text(json.dumps({"goal": "Test goal"}), encoding="utf-8")
    (run_dir / "report.md").write_text("# Report\nAll good.", encoding="utf-8")

    state = ServeState(_FakeAgent(tmp_path))
    state.emit_custom_event("plan_created", {"run_id": "20261230_120000", "goal": "Test goal"})
    assert state.get_active_run()["active_run"]["run_id"] == "20261230_120000"

    srv = create_serve_server(state, host="127.0.0.1", port=0)
    port = srv.server_address[1]
    t = Thread(target=srv.serve_forever, daemon=True)
    t.start()
    try:
        base = f"http://127.0.0.1:{port}"
        hdrs = {"Authorization": f"Bearer {state.token}"}
        runs = json.loads(
            urllib.request.urlopen(urllib.request.Request(base + "/runs", headers=hdrs))
            .read()
            .decode()
        )
        assert runs["runs"][0]["id"] == "20261230_120000"

        rep = json.loads(
            urllib.request.urlopen(
                urllib.request.Request(base + "/runs/20261230_120000/report", headers=hdrs)
            )
            .read()
            .decode()
        )
        assert "All good." in rep["report"]
    finally:
        srv.shutdown()
        srv.server_close()
        state.close()
