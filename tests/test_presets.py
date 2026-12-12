"""Tests for per-model presets and compact tool descriptions (Session 3.8)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from butter.agent import compute_context_budget
from butter.cli import build_agent, handle_preset_command
from butter.core import Message
from butter.providers import FakeProvider, OllamaProvider, lookup_preset
from butter.tools import create_default_registry


def test_lookup_preset_exact_family_cloud_and_fallback() -> None:
    """lookup_preset resolves exact, alias, family prefix, cloud, and local fallback."""
    p7 = lookup_preset("qwen2.5-coder:7b")
    assert p7.num_ctx == 8192
    assert p7.short_descriptions is True
    assert p7.tool_calling == "native"

    p7_variant = lookup_preset("qwen2.5-coder:7b-instruct-q4_K_M")
    assert p7_variant == p7

    p3 = lookup_preset("3b")
    assert p3.name == "qwen2.5-coder:3b"
    assert p3.num_ctx == 6144
    assert p3.tool_calling == "unreliable"
    assert p3.short_descriptions is True

    p_cloud = lookup_preset("gemini-2.0-flash")
    assert p_cloud.name == "default-cloud"
    assert p_cloud.num_ctx == 32000
    assert p_cloud.short_descriptions is False

    p_cloud_prov = lookup_preset("custom-model", provider="openai")
    assert p_cloud_prov.name == "default-cloud"

    p_fallback = lookup_preset("unknown-local-model")
    assert p_fallback.name == "default-local"
    assert p_fallback.short_descriptions is True


def test_compact_tool_descriptions_and_ollama_formatting(tmp_path: Path) -> None:
    """compact=True trims tool & parameter descriptions and shrinks Ollama tool payload."""
    registry = create_default_registry(root=tmp_path)
    tools = registry.list_tools()

    p_3b = OllamaProvider(model="qwen2.5-coder:3b")
    p_cloud = OllamaProvider(model="gemini-2.0-flash", short_descriptions=False)
    assert p_3b.short_descriptions is True
    assert p_cloud.short_descriptions is False

    compact_specs = p_3b._format_tools_for_ollama(tools)
    full_specs = p_cloud._format_tools_for_ollama(tools)

    compact_bytes = len(json.dumps(compact_specs))
    full_bytes = len(json.dumps(full_specs))
    assert compact_bytes < full_bytes

    for spec in compact_specs:
        props = spec["function"]["parameters"].get("properties", {})
        for prop in props.values():
            assert "description" not in prop


def test_build_agent_applies_preset_and_switch_changes_prompt_size(tmp_path: Path) -> None:
    """Switching between 3B and cloud presets visibly changes prompt and tool token sizes."""
    ws = tmp_path / "ws"
    ws.mkdir()

    agent = build_agent(model="qwen2.5-coder:3b", workspace_path=ws)
    assert agent.config.preset_name == "qwen2.5-coder:3b"
    assert agent.config.context_window_tokens == 6144
    assert agent.config.short_descriptions is True

    # Swap to FakeProvider with initial system message to test switching in-session
    agent.provider = FakeProvider(responses=[])
    agent.messages = [Message(role="system", content=agent.build_system_prompt())]

    b_3b = compute_context_budget(agent, window_tokens=agent.config.context_window_tokens)
    sys_3b = next(z.used_tokens for z in b_3b.zones if z.name == "System prompt")
    tools_3b = next(z.used_tokens for z in b_3b.zones if z.name == "Tool definitions")

    assert handle_preset_command(agent, "cloud") is True
    assert agent.config.preset_name == "default-cloud"
    assert agent.config.context_window_tokens == 32000
    assert agent.config.short_descriptions is False

    b_cloud = compute_context_budget(agent, window_tokens=agent.config.context_window_tokens)
    sys_cloud = next(z.used_tokens for z in b_cloud.zones if z.name == "System prompt")
    tools_cloud = next(z.used_tokens for z in b_cloud.zones if z.name == "Tool definitions")

    assert sys_cloud > sys_3b
    assert tools_cloud > tools_3b
    assert handle_preset_command(agent, "nonexistent") is False


def test_main_preset_and_context_slash_commands(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Through cli.main(), /preset switches preset and updates /context window & sizes."""
    from butter import cli as cli_mod

    ws = tmp_path / "ws"
    ws.mkdir()

    inputs = iter(["/preset", "/preset cloud", "/context", "/preset 3b", "exit"])
    monkeypatch.setattr("builtins.input", lambda _prompt="": next(inputs))
    rc = cli_mod.main(["--workspace", str(ws), "--model", "qwen2.5-coder:3b", "chat"])
    assert rc == 0

    out = capsys.readouterr().out
    assert "[preset] Active: qwen2.5-coder:3b" in out
    assert "[preset] Switched to 'default-cloud'" in out
    assert "window=32000 tok" in out
    assert "[preset] Switched to 'qwen2.5-coder:3b'" in out
