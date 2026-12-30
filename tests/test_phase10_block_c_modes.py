"""Tests for Phase 10 Block 10C: custom orchestration modes and endpoints."""

from __future__ import annotations

import json
import urllib.request
from pathlib import Path
from threading import Thread
from types import SimpleNamespace

import pytest

from butter.permissions.engine import PermissionEngine
from butter.permissions.guard import WorkspaceGuard
from butter.roles import (
    CustomMode,
    RoleEndpoint,
    delete_custom_mode,
    load_custom_modes,
    save_custom_mode,
    validate_custom_mode,
)
from butter.serve import ServeState, create_serve_server
from butter.tools.executor import ToolExecutor
from butter.tools.registry import ToolRegistry
from butter.ui.events import EventBus


class _FakeAgent:
    def __init__(self, workspace_root: Path) -> None:
        self.workspace_root = workspace_root
        self.config = SimpleNamespace(
            context_window_tokens=8192, ollama_url="http://127.0.0.1:11434"
        )
        self.provider = SimpleNamespace(name="ollama", model="qwen2.5-coder:3b")
        self.messages = []
        self.event_bus = EventBus()
        self.executor = ToolExecutor(
            registry=ToolRegistry(),
            policy=PermissionEngine(mode="ask"),
            guard=WorkspaceGuard(workspace_root),
        )


def test_custom_modes_toml_and_presets(tmp_path: Path) -> None:
    gpath = tmp_path / "global_modes.toml"
    ws = tmp_path / "ws"
    ws.mkdir()

    m_global = CustomMode(
        id="my-flow",
        label="Global Flow",
        planner=RoleEndpoint("ollama", "qwen2.5-coder:7b"),
        worker=RoleEndpoint("ollama", "qwen2.5-coder:3b"),
        reviewer=RoleEndpoint("ollama", "qwen2.5-coder:7b"),
    )
    save_custom_mode(m_global, gpath)

    m_ws = CustomMode(
        id="my-flow",
        label="Workspace Override",
        planner=RoleEndpoint("deepseek", "deepseek-chat"),
        worker=RoleEndpoint("ollama", "qwen2.5-coder:3b"),
        reviewer=RoleEndpoint("ollama", "qwen2.5-coder:7b"),
    )
    save_custom_mode(m_ws, ws / ".butter" / "modes.toml")

    loaded = {m.id: m for m in load_custom_modes(ws, global_modes_path=gpath)}
    assert "local-duo" in loaded and loaded["local-duo"].preset is True
    assert "hybrid-cloud-plan" in loaded and loaded["hybrid-cloud-plan"].has_cloud is True
    assert loaded["my-flow"].label == "Workspace Override"

    with pytest.raises(ValueError):
        save_custom_mode(loaded["local-duo"], ws / ".butter" / "modes.toml")

    assert delete_custom_mode("my-flow", ws / ".butter" / "modes.toml") is True


def test_validate_custom_mode_warnings() -> None:
    m = CustomMode(
        id="swap-test",
        label="Swap",
        planner=RoleEndpoint("ollama", "qwen2.5-coder:7b"),
        worker=RoleEndpoint("ollama", "qwen2.5-coder:3b"),
        reviewer=RoleEndpoint("ollama", "qwen2.5-coder:7b"),
    )
    res = validate_custom_mode(m, installed_ollama={"qwen2.5-coder:3b"})
    assert res["ok"] is True
    assert any("not found" in w for w in res["warnings"])
    assert any("swap" in w.lower() for w in res["warnings"])


def test_serve_modes_endpoints(tmp_path: Path) -> None:
    state = ServeState(_FakeAgent(tmp_path))
    srv = create_serve_server(state, host="127.0.0.1", port=0)
    port = srv.server_address[1]
    t = Thread(target=srv.serve_forever, daemon=True)
    t.start()
    try:
        base = f"http://127.0.0.1:{port}"
        hdrs = {"Authorization": f"Bearer {state.token}", "Content-Type": "application/json"}

        listed = json.loads(
            urllib.request.urlopen(
                urllib.request.Request(base + "/modes", headers=hdrs)
            ).read().decode()
        )
        assert any(m["id"] == "local-duo" for m in listed["modes"])

        created = json.loads(
            urllib.request.urlopen(
                urllib.request.Request(
                    base + "/modes",
                    data=json.dumps({"id": "fast-duo", "label": "Fast Duo"}).encode(),
                    headers=hdrs,
                    method="POST",
                )
            ).read().decode()
        )
        assert created["mode"]["id"] == "fast-duo"

        deleted = json.loads(
            urllib.request.urlopen(
                urllib.request.Request(base + "/modes/fast-duo", headers=hdrs, method="DELETE")
            ).read().decode()
        )
        assert deleted["ok"] is True
    finally:
        srv.shutdown()
        srv.server_close()
        state.close()
