"""Tests for layered configuration schema, loader, and /config command (Session 3.1)."""

from __future__ import annotations

import io
import json
from pathlib import Path
from typing import Any

import pytest

from butter.cli import build_agent, handle_config_command, run_interactive_chat
from butter.config import ButterConfig, format_config_table, load_config
from butter.providers import FakeProvider


def test_load_config_defaults_and_sources(tmp_path: Path) -> None:
    """With no files/env/flags, all values come from 'default'."""
    loaded = load_config(
        workspace_root=tmp_path / "ws",
        global_config_dir=tmp_path / "global",
        env={},
        flags={},
    )
    assert loaded.config == ButterConfig()
    assert all(src == "default" for src in loaded.sources.values())


def test_load_config_layered_precedence_and_sources(tmp_path: Path) -> None:
    """Precedence is default < global < project < env < flag, with exact source labels."""
    g_dir = tmp_path / "global"
    g_dir.mkdir()
    (g_dir / "config.toml").write_text(
        'provider = "openai"\nmodel = "global-model"\nnum_ctx = 4096\noffline = true\n',
        encoding="utf-8",
    )

    ws = tmp_path / "ws"
    (ws / ".butter").mkdir(parents=True)
    (ws / ".butter" / "config.json").write_text(
        json.dumps({"model": "project-model", "max_turns": 25, "temperature": 0.5}),
        encoding="utf-8",
    )

    loaded = load_config(
        workspace_root=ws,
        global_config_dir=g_dir,
        env={"BUTTER_MAX_TURNS": "30", "BUTTER_NO_WEB": "true"},
        flags={"model": "flag-model"},
    )

    assert loaded.config.provider == "openai"
    assert loaded.sources["provider"].startswith("global (")
    assert loaded.config.num_ctx == 4096
    assert loaded.sources["num_ctx"].startswith("global (")
    assert loaded.config.offline is True
    assert loaded.sources["offline"].startswith("global (")

    assert loaded.config.temperature == 0.5
    assert loaded.sources["temperature"].startswith("project (")

    assert loaded.config.max_turns == 30
    assert loaded.sources["max_turns"] == "env (BUTTER_MAX_TURNS)"
    assert loaded.config.no_web is True
    assert loaded.sources["no_web"] == "env (BUTTER_NO_WEB)"

    assert loaded.config.model == "flag-model"
    assert loaded.sources["model"] == "flag"
    assert loaded.sources["mode"] == "default"


def test_load_config_invalid_bool_raises(tmp_path: Path) -> None:
    """Invalid boolean env string raises ValueError."""
    with pytest.raises(ValueError, match="Invalid boolean value"):
        load_config(
            workspace_root=tmp_path,
            global_config_dir=tmp_path / "g",
            env={"BUTTER_OFFLINE": "maybe"},
        )


def test_config_command_and_chat_integration(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """/config prints each resolved value and its winning source."""
    loaded = load_config(
        workspace_root=tmp_path,
        global_config_dir=tmp_path / "g",
        env={"BUTTER_MODEL": "qwen2.5-coder:7b"},
        flags={"mode": "plan"},
    )
    out = io.StringIO()
    assert handle_config_command(loaded, output=out) is True
    table = out.getvalue()
    assert "qwen2.5-coder:7b" in table
    assert "env (BUTTER_MODEL)" in table
    assert "plan" in table
    assert "flag" in table
    assert format_config_table(loaded).strip() == table.strip()

    agent = build_agent(workspace_path=tmp_path, provider=FakeProvider(responses=[]))
    inputs = iter(["/config", "/exit"])
    rc = run_interactive_chat(
        agent,
        new_session=True,
        input_fn=lambda _: next(inputs),
        loaded_config=loaded,
    )
    assert rc == 0
    captured = capsys.readouterr().out
    assert "env (BUTTER_MODEL)" in captured
    assert "flag" in captured


def test_main_passes_model_and_mode_flags_and_prints_model_banner(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """main() passes --model/--mode to load_config() (source='flag') and banner shows model."""
    from butter import cli as cli_mod

    orig_build_agent = cli_mod.build_agent
    captured_banner_model: list[str] = []

    def _wrapped_build_agent(**kwargs: Any) -> Any:
        agent = orig_build_agent(**kwargs)
        captured_banner_model.append(getattr(agent.provider, "model", ""))
        return agent

    monkeypatch.setattr(cli_mod, "build_agent", _wrapped_build_agent)
    inputs = iter(["/config", "/exit"])
    monkeypatch.setattr("builtins.input", lambda _prompt="": next(inputs))

    rc = cli_mod.main(
        ["--workspace", str(tmp_path), "--model", "qwen2.5-coder:7b", "--mode", "plan", "chat"]
    )
    assert rc == 0
    assert captured_banner_model == ["qwen2.5-coder:7b"]

    out = capsys.readouterr().out
    assert "model: qwen2.5-coder:7b |" in out
    assert "model: ollama |" not in out
    assert "qwen2.5-coder:7b" in out
    assert "plan" in out
    # Both model and mode rows must show 'flag' as source
    flag_lines = [line for line in out.splitlines() if "flag" in line]
    assert any(line.startswith("model ") and "qwen2.5-coder:7b" in line for line in flag_lines)
    assert any(line.startswith("mode ") and "plan" in line for line in flag_lines)
