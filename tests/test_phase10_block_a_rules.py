"""Tests for Phase 10 Block 10A: per-workspace rules CRUD, isolation, and endpoints."""

from __future__ import annotations

import json
import urllib.error
import urllib.request
from io import StringIO
from pathlib import Path
from threading import Thread
from types import SimpleNamespace

import pytest

from butter.cli import handle_rules_command
from butter.permissions.engine import PermissionEngine
from butter.permissions.guard import WorkspaceGuard
from butter.rules.loader import (
    RulesLoader,
    delete_workspace_rule,
    get_workspace_rule,
    list_workspace_rules,
    toggle_workspace_rule,
    write_workspace_rule,
)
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


def test_workspace_rules_crud_and_isolation(tmp_path: Path) -> None:
    ws_a = tmp_path / "proj_a"
    ws_b = tmp_path / "proj_b"
    ws_a.mkdir()
    ws_b.mkdir()

    created = write_workspace_rule(ws_a, "py-style", "Use type hints.", priority=80)
    assert created["name"] == "py-style"
    assert created["priority"] == 80
    assert created["enabled"] is True

    with pytest.raises(FileExistsError):
        write_workspace_rule(ws_a, "py-style", "dup", overwrite=False)

    assert len(list_workspace_rules(ws_a)) == 1
    assert list_workspace_rules(ws_b) == []

    toggled = toggle_workspace_rule(ws_a, "py-style", False)
    assert toggled["enabled"] is False
    assert get_workspace_rule(ws_a, "py-style")["enabled"] is False

    assert delete_workspace_rule(ws_a, "py-style") is True
    assert list_workspace_rules(ws_a) == []


def test_workspace_rule_name_rejects_traversal(tmp_path: Path) -> None:
    with pytest.raises(ValueError):
        write_workspace_rule(tmp_path, "../escape", "bad")
    with pytest.raises(ValueError):
        write_workspace_rule(tmp_path, "sub/rule", "bad")


def test_cli_rules_subcommands(tmp_path: Path) -> None:
    loader = RulesLoader(workspace_root=tmp_path)
    buf = StringIO()
    handle_rules_command(loader, arg="add style Use dataclasses.", output=buf)
    assert "Created 'style'" in buf.getvalue()

    buf2 = StringIO()
    handle_rules_command(loader, arg="off style", output=buf2)
    assert "now off" in buf2.getvalue()

    buf3 = StringIO()
    handle_rules_command(loader, arg="rm style", output=buf3)
    assert "Deleted 'style'" in buf3.getvalue()


def test_serve_rules_endpoints(tmp_path: Path) -> None:
    agent = _FakeAgent(tmp_path)
    state = ServeState(agent)
    srv = create_serve_server(state, host="127.0.0.1", port=0)
    port = srv.server_address[1]
    t = Thread(target=srv.serve_forever, daemon=True)
    t.start()
    try:
        base = f"http://127.0.0.1:{port}"
        hdrs = {"Authorization": f"Bearer {state.token}", "Content-Type": "application/json"}

        # Create
        req = urllib.request.Request(
            base + "/rules",
            data=json.dumps({"name": "r1", "text": "Always test.", "priority": 90}).encode(),
            headers=hdrs,
            method="POST",
        )
        res = json.loads(urllib.request.urlopen(req).read().decode())
        assert res["rule"]["name"] == "r1"

        # List
        req_get = urllib.request.Request(base + "/rules", headers=hdrs, method="GET")
        listed = json.loads(urllib.request.urlopen(req_get).read().decode())
        assert listed["rules_applied"] == ["r1"]

        # Toggle off
        req_patch = urllib.request.Request(
            base + "/rules/r1",
            data=json.dumps({"enabled": False}).encode(),
            headers=hdrs,
            method="PATCH",
        )
        toggled = json.loads(urllib.request.urlopen(req_patch).read().decode())
        assert toggled["rule"]["enabled"] is False

        # Delete
        req_del = urllib.request.Request(base + "/rules/r1", headers=hdrs, method="DELETE")
        deleted = json.loads(urllib.request.urlopen(req_del).read().decode())
        assert deleted["ok"] is True
    finally:
        srv.shutdown()
        srv.server_close()
        state.close()
