"""Tests for Block D: serve endpoints and CLI /settings, /tools, /rules, /sessions."""

from __future__ import annotations

import http.client
import json
import threading
from pathlib import Path

from butter.cli import build_agent, run_interactive_chat
from butter.core import Message
from butter.providers.base import ChatResponse, Provider
from butter.serve import ServeState, create_serve_server


class _DummyProv(Provider):
    name = "ollama"
    model = "qwen2.5-coder:3b"

    def chat(self, *args, **kwargs):
        return ChatResponse(message=Message(role="assistant", content="ok"))


def _req(port: int, token: str, method: str, path: str, body: dict | None = None):
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    headers = {"Authorization": f"Bearer {token}"}
    raw = None
    if body is not None:
        raw = json.dumps(body).encode("utf-8")
        headers["Content-Type"] = "application/json"
    conn.request(method, path, body=raw, headers=headers)
    resp = conn.getresponse()
    data = json.loads(resp.read().decode("utf-8"))
    conn.close()
    return resp.status, data


def test_block_d_serve_integrations_and_clear_attachments(tmp_path: Path) -> None:
    ag = build_agent(model="qwen2.5-coder:3b", provider=_DummyProv(), workspace_path=tmp_path)
    state = ServeState(ag)
    srv = create_serve_server(state, host="127.0.0.1", port=0)
    port = srv.server_address[1]
    th = threading.Thread(target=srv.serve_forever, daemon=True)
    th.start()
    try:
        st, mcp_add = _req(
            port, state.token, "POST", "/integrations/mcp", {"action": "add", "name": "fetch"}
        )
        assert st == 200
        assert any(s["name"] == "fetch" for s in mcp_add["mcp_servers"])

        st2, mcp_rm = _req(
            port, state.token, "POST", "/integrations/mcp", {"action": "remove", "name": "fetch"}
        )
        assert st2 == 200
        assert mcp_rm["mcp_servers"] == []

        st3, clr = _req(port, state.token, "POST", "/attachments/clear", {})
        assert st3 == 200
        assert clr["ok"] is True
    finally:
        srv.shutdown()
        srv.server_close()


def test_block_d_cli_settings_tools_rules_sessions(tmp_path: Path, capsys) -> None:
    ag = build_agent(model="qwen2.5-coder:3b", provider=_DummyProv(), workspace_path=tmp_path)
    cmds = iter(["/settings", "/tools", "/rules", "/sessions", "exit"])
    rc = run_interactive_chat(agent=ag, new_session=True, input_fn=lambda _: next(cmds))
    assert rc == 0
    out = capsys.readouterr().out
    assert "context window:" in out
    assert "search: SearXNG=" in out
    assert "attachments:" in out
    assert "MCP servers:" in out
    assert "Search: SearXNG=" in out
    assert "Rules budget:" in out
