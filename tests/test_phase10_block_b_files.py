"""Tests for Phase 10 Block 10B: @ workspace file listing and attachment guards."""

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


def test_list_workspace_files_filters_sensitive_and_ignored(tmp_path: Path) -> None:
    (tmp_path / ".gitignore").write_text("ignored.log\nsecret_dir/\n", encoding="utf-8")
    (tmp_path / "calculator.py").write_text("def add(a, b): return a + b\n", encoding="utf-8")
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests" / "test_calculator.py").write_text("assert True\n", encoding="utf-8")
    (tmp_path / ".env").write_text("API_KEY=secret\n", encoding="utf-8")
    (tmp_path / "ignored.log").write_text("log\n", encoding="utf-8")
    (tmp_path / "node_modules").mkdir()
    (tmp_path / "node_modules" / "pkg.js").write_text("x\n", encoding="utf-8")

    state = ServeState(_FakeAgent(tmp_path))
    try:
        rows = state.list_workspace_files("calc", limit=20)
        paths = [r["path"] for r in rows]
        assert paths == ["calculator.py", "tests/test_calculator.py"]

        all_rows = state.list_workspace_files("", limit=50)
        all_paths = [r["path"] for r in all_rows]
        assert ".env" not in all_paths
        assert "ignored.log" not in all_paths
        assert "node_modules/pkg.js" not in all_paths
    finally:
        state.close()


def test_attachments_block_sensitive_and_truncate_large(tmp_path: Path) -> None:
    (tmp_path / ".env").write_text("SECRET=123\n", encoding="utf-8")
    big = "\n".join(f"line {i}: " + ("x" * 100) for i in range(250))
    (tmp_path / "big.py").write_text(big, encoding="utf-8")

    state = ServeState(_FakeAgent(tmp_path))
    try:
        prompt, warnings = state.prepare_prompt_with_attachments(
            "Check these",
            [{"path": ".env"}, {"path": "../outside.txt"}, {"path": "big.py"}],
        )
        assert "SECRET=123" not in prompt
        assert '<file path="big.py"' in prompt
        assert "lines omitted" in prompt
        assert any(".env" in w for w in warnings)
        assert any("Truncated" in w for w in warnings)
    finally:
        state.close()


def test_serve_files_endpoint(tmp_path: Path) -> None:
    (tmp_path / "app.py").write_text("print(1)\n", encoding="utf-8")
    state = ServeState(_FakeAgent(tmp_path))
    srv = create_serve_server(state, host="127.0.0.1", port=0)
    port = srv.server_address[1]
    t = Thread(target=srv.serve_forever, daemon=True)
    t.start()
    try:
        req = urllib.request.Request(
            f"http://127.0.0.1:{port}/files?q=app",
            headers={"Authorization": f"Bearer {state.token}"},
        )
        res = json.loads(urllib.request.urlopen(req).read().decode())
        assert [f["path"] for f in res["files"]] == ["app.py"]
    finally:
        srv.shutdown()
        srv.server_close()
        state.close()
