"""Tests for Block B: Skills panel endpoints, validation, toggle persistence, and CLI."""

from __future__ import annotations

import http.client
import json
import threading
from pathlib import Path

from butter.cli import build_agent, run_interactive_chat
from butter.core import Message
from butter.providers.base import ChatResponse, Provider
from butter.serve import ServeState, create_serve_server
from butter.skills.loader import load_skills, select_skills_for_prompt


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


def test_skills_endpoints_validation_toggle_and_delete(tmp_path: Path) -> None:
    ag = build_agent(model="qwen2.5-coder:3b", provider=_DummyProv(), workspace_path=tmp_path)
    state = ServeState(ag)
    srv = create_serve_server(state, host="127.0.0.1", port=0)
    port = srv.server_address[1]
    th = threading.Thread(target=srv.serve_forever, daemon=True)
    th.start()
    try:
        # Bad names & traversal rejected
        for bad in ("../evil", "Bad Name", "a/b"):
            st, _ = _req(
                port,
                state.token,
                "POST",
                "/skills",
                {"name": bad, "description": "Use when testing", "instructions": "Do x."},
            )
            assert st == 400

        # Create valid workspace skill
        st, data = _req(
            port,
            state.token,
            "POST",
            "/skills",
            {"name": "my-skill", "description": "Use when linting", "instructions": "Run ruff."},
        )
        assert st == 200
        assert any(s["name"] == "my-skill" and s["source"] == "workspace" for s in data["skills"])

        # Overwrite without confirm -> 409
        st_conflict, _ = _req(
            port,
            state.token,
            "POST",
            "/skills",
            {"name": "my-skill", "description": "Use when linting", "instructions": "New."},
        )
        assert st_conflict == 409

        # Overwrite with confirm -> 200
        st_ov, _ = _req(
            port,
            state.token,
            "POST",
            "/skills",
            {
                "name": "my-skill",
                "description": "Use when linting",
                "instructions": "Run ruff and mypy.",
                "overwrite": True,
            },
        )
        assert st_ov == 200

        # Toggle off persists and excludes from select_skills_for_prompt
        st_tog, _ = _req(
            port, state.token, "POST", "/skills/toggle", {"name": "my-skill", "enabled": False}
        )
        assert st_tog == 200
        loaded = load_skills(tmp_path)
        meta, _ = select_skills_for_prompt(loaded, "my-skill", window_tokens=6144)
        assert all(m["name"] != "my-skill" for m in meta)

        # Over-2000 token skill instructions rejected
        st_big, err_big = _req(
            port,
            state.token,
            "POST",
            "/skills",
            {
                "name": "huge-skill",
                "description": "Use when huge",
                "instructions": "word " * 2200,
            },
        )
        assert st_big == 400
        assert "2000" in err_big["error"]

        # Delete workspace skill
        st_del, _ = _req(port, state.token, "POST", "/skills/delete", {"name": "my-skill"})
        assert st_del == 200
        assert all(s.name != "my-skill" for s in load_skills(tmp_path))
    finally:
        srv.shutdown()
        srv.server_close()


def test_cli_skills_commands(tmp_path: Path, capsys) -> None:
    ag = build_agent(model="qwen2.5-coder:3b", provider=_DummyProv(), workspace_path=tmp_path)
    cmds = iter(
        [
            "/skills add cli-sk | Use when cli testing | Always verify exit code.",
            "/skills list",
            "/skills off cli-sk",
            "/skills on cli-sk",
            "/skills remove cli-sk",
            "exit",
        ]
    )
    rc = run_interactive_chat(agent=ag, new_session=True, input_fn=lambda _: next(cmds))
    assert rc == 0
    out = capsys.readouterr().out
    assert "Saved 'cli-sk'" in out
    assert "[on] [workspace] cli-sk" in out
    assert "'cli-sk' turned off" in out
    assert "'cli-sk' turned on" in out
    assert "Removed 'cli-sk'" in out
