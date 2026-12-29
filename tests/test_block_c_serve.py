"""Tests for Phase 9 Block C: butter serve localhost backend, bearer auth, SSE, permissions."""

from __future__ import annotations

import json
import threading
import urllib.error
import urllib.request
from pathlib import Path
from queue import Queue
from typing import Any

import pytest

from butter.agent.loop import Agent, AgentConfig
from butter.core import Message, Risk
from butter.permissions import PermissionEngine, PromptChoice, WorkspaceGuard
from butter.providers.base import ChatResponse, Provider, Usage
from butter.serve import ServeState, create_serve_server
from butter.tools.executor import ToolExecutor
from butter.tools.registry import ToolRegistry
from butter.ui.events import PermissionNeeded


class _StubProvider(Provider):
    name = "ollama"
    model = "qwen2.5-coder:7b"

    def chat(
        self,
        messages: list[Message],
        tools: list[dict[str, Any]] | None = None,
        on_delta: Any = None,
        cancel: Any = None,
    ) -> ChatResponse:
        return ChatResponse(
            message=Message(role="assistant", content="ok"),
            usage=Usage(prompt_tokens=5, completion_tokens=2),
        )


def test_serve_refuses_non_loopback_host(tmp_path: Path) -> None:
    guard = WorkspaceGuard(tmp_path)
    agent = Agent(
        provider=_StubProvider(),
        executor=ToolExecutor(registry=ToolRegistry(), policy=PermissionEngine(), guard=guard),
        config=AgentConfig(max_turns=2),
    )
    state = ServeState(agent, token="tok123")
    try:
        with pytest.raises(ValueError, match="non-loopback"):
            create_serve_server(state, host="0.0.0.0", port=0)
    finally:
        state.close()


def test_serve_auth_settings_models_and_permission_roundtrip(tmp_path: Path) -> None:
    guard = WorkspaceGuard(tmp_path)
    agent = Agent(
        provider=_StubProvider(),
        executor=ToolExecutor(registry=ToolRegistry(), policy=PermissionEngine(), guard=guard),
        config=AgentConfig(max_turns=2),
    )
    state = ServeState(agent, token="secret-tok")
    srv = create_serve_server(state, host="127.0.0.1", port=0)
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    base = f"http://127.0.0.1:{srv.server_address[1]}"
    try:
        # 1. Unauthenticated /settings is 401
        with pytest.raises(urllib.error.HTTPError) as err:
            urllib.request.urlopen(f"{base}/settings", timeout=2)
        assert err.value.code == 401

        # 2. /health works without auth
        with urllib.request.urlopen(f"{base}/health", timeout=2) as resp:
            assert json.loads(resp.read().decode("utf-8"))["ok"] is True

        # 3. /models and /settings update
        req_models = urllib.request.Request(
            f"{base}/models", headers={"Authorization": "Bearer secret-tok"}
        )
        with urllib.request.urlopen(req_models, timeout=2) as resp:
            models = json.loads(resp.read().decode("utf-8"))["models"]
            assert models[0]["id"] == "qwen2.5-coder:7b"

        req_set = urllib.request.Request(
            f"{base}/settings",
            data=json.dumps({"mode": "plan"}).encode("utf-8"),
            headers={
                "Authorization": "Bearer secret-tok",
                "Content-Type": "application/json",
            },
            method="POST",
        )
        with urllib.request.urlopen(req_set, timeout=2) as resp:
            assert json.loads(resp.read().decode("utf-8"))["mode"] == "plan"

        # 4. PermissionNeeded -> POST /permission resolves queue
        q: Queue[PromptChoice] = Queue()
        sub_q = state.subscribe()
        agent.event_bus.emit(
            PermissionNeeded(preview="diff", risk=Risk.WRITE, tool_name="write_file", reply=q)
        )
        ev_name, ev_data = sub_q.get(timeout=2)
        assert ev_name == "permission_needed"
        perm_id = ev_data["id"]

        req_perm = urllib.request.Request(
            f"{base}/permission",
            data=json.dumps({"id": perm_id, "choice": "y"}).encode("utf-8"),
            headers={
                "Authorization": "Bearer secret-tok",
                "Content-Type": "application/json",
            },
            method="POST",
        )
        with urllib.request.urlopen(req_perm, timeout=2) as resp:
            assert json.loads(resp.read().decode("utf-8"))["ok"] is True
        assert q.get(timeout=2) == "y"
    finally:
        srv.shutdown()
        srv.server_close()
        state.close()
