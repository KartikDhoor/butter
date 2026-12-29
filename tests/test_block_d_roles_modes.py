"""Tests for Phase 9 Block D: Ask/Plan/Act modes, per-role models, settings sync."""

from __future__ import annotations

import tomllib
from pathlib import Path

import pytest

from butter.permissions import PermissionEngine, WorkspaceGuard
from butter.roles import (
    RoleSettings,
    map_interaction_to_permission_mode,
    save_role_settings,
)
from butter.tools.fs_write import WriteFileTool
from butter.tools.read_tools import ReadFileTool


def test_interaction_modes_map_to_strict_read_only_for_ask_and_plan(tmp_path: Path) -> None:
    guard = WorkspaceGuard(tmp_path)
    read_tool = ReadFileTool(guard=guard)
    write_tool = WriteFileTool(guard=guard)

    assert map_interaction_to_permission_mode("ask") == "plan"
    assert map_interaction_to_permission_mode("plan") == "plan"
    assert map_interaction_to_permission_mode("act") == "ask"

    ask_engine = PermissionEngine(mode=map_interaction_to_permission_mode("ask"))
    visible = ask_engine.filter_tools([read_tool, write_tool])
    assert [t.name for t in visible] == ["read_file"]
    assert ask_engine.decide(write_tool, {"path": "x.py", "content": "1"}).allowed is False

    with pytest.raises(ValueError, match="Unsupported interaction mode"):
        map_interaction_to_permission_mode("bogus")


def test_role_settings_patch_and_toml_persistence(tmp_path: Path) -> None:
    rs = RoleSettings()
    rs.apply_patch(
        {
            "mode": "plan",
            "roles": {"worker": {"provider": "ollama", "model": "qwen2.5-coder:7b"}},
            "planner": {"mode": "auto", "approve": "never", "review": "final"},
        }
    )
    assert rs.interaction_mode == "plan"
    assert rs.worker.model == "qwen2.5-coder:7b"
    assert rs.planner_mode == "auto"
    assert rs.planner_approve == "never"
    assert rs.planner_review == "final"

    cfg_path = tmp_path / ".butter" / "config.toml"
    save_role_settings(rs, cfg_path)
    parsed = tomllib.loads(cfg_path.read_text(encoding="utf-8"))
    assert parsed["roles"]["worker"]["model"] == "qwen2.5-coder:7b"
    assert parsed["planner"]["review"] == "final"
    assert len(rs.model_entries()) == 4
