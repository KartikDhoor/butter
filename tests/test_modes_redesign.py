"""Tests for Block C: Modes presets, active marker, and CLI /modes switching."""

from __future__ import annotations

from pathlib import Path

from butter.cli import build_agent, run_interactive_chat
from butter.core import Message
from butter.providers.base import ChatResponse, Provider
from butter.roles import load_custom_modes


class _DummyProv(Provider):
    name = "ollama"
    model = "qwen2.5-coder:3b"

    def chat(self, *args, **kwargs):
        return ChatResponse(message=Message(role="assistant", content="ok"))


def test_presets_and_cli_mode_switch(tmp_path: Path, capsys) -> None:
    modes = load_custom_modes(tmp_path)
    ids = [m.id for m in modes]
    assert ids[:3] == ["local-duo", "hybrid-cloud-plan", "all-cloud"]
    assert modes[0].label == "Local small (3B/7B)"
    assert modes[1].label == "Cloud plan + local build"
    assert modes[2].label == "All cloud"

    ag = build_agent(model="qwen2.5-coder:3b", provider=_DummyProv(), workspace_path=tmp_path)
    cmds = iter(["/modes local-duo", "/modes", "exit"])
    rc = run_interactive_chat(agent=ag, new_session=True, input_fn=lambda _: next(cmds))
    assert rc == 0
    out = capsys.readouterr().out
    assert "Active mode is now 'local-duo'." in out
    assert "(active)" in out
    assert "Selected" not in out
