"""Tests for Phase 10 Block 10D: context-adaptive skills loader and tiering."""

from __future__ import annotations

import json
import urllib.request
from pathlib import Path
from threading import Thread
from types import SimpleNamespace

from butter.permissions.engine import PermissionEngine
from butter.permissions.guard import WorkspaceGuard
from butter.serve import ServeState, create_serve_server
from butter.skills.loader import load_skills, select_skills_for_prompt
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


def test_skill_precedence_and_tier_selection(tmp_path: Path) -> None:
    gdir = tmp_path / "global_skills" / "pytest-flow"
    gdir.mkdir(parents=True)
    (gdir / "SKILL.md").write_text(
        "---\nname: pytest-flow\ntriggers: [pytest, test]\n---\n\n"
        "## compact\n- Run pytest -q.\n\n## full\n- Global full.\n",
        encoding="utf-8",
    )

    ws = tmp_path / "ws"
    wdir = ws / ".butter" / "skills" / "pytest-flow"
    wdir.mkdir(parents=True)
    (wdir / "SKILL.md").write_text(
        "---\nname: pytest-flow\ntriggers: [pytest, test]\n---\n\n"
        "## compact\n- Workspace compact.\n\n"
        "## full\n- Workspace full detailed guide.\n" + ("Detail line.\n" * 40),
        encoding="utf-8",
    )

    skills = load_skills(ws, global_skills_dir=tmp_path / "global_skills")
    assert len(skills) == 1
    assert skills[0].source == "workspace"

    small_meta, small_txt = select_skills_for_prompt(
        skills, "please run pytest", window_tokens=4096
    )
    assert small_meta[0]["tier"] == "compact"
    assert "Workspace compact." in small_txt

    big_meta, big_txt = select_skills_for_prompt(
        skills, "please run pytest", window_tokens=65536
    )
    assert big_meta[0]["tier"] == "full"
    assert "Workspace full detailed guide." in big_txt


def test_skill_auto_compact_cache_and_invalidation(tmp_path: Path) -> None:
    ws = tmp_path / "ws"
    sdir = ws / ".butter" / "skills" / "style"
    sdir.mkdir(parents=True)
    skill_md = sdir / "SKILL.md"
    skill_md.write_text(
        "---\nname: style\ntriggers: [style]\n---\n\n"
        "# Style Guide\n- Use type hints.\n" + ("Long prose explanation.\n" * 120),
        encoding="utf-8",
    )

    skills1 = load_skills(ws, global_skills_dir=tmp_path / "empty_global")
    cache_file = sdir / "SKILL.compact.cache.md"
    assert cache_file.is_file()
    assert skills1[0].compact
    old_hash = skills1[0].source_hash

    skill_md.write_text(
        "---\nname: style\ntriggers: [style]\n---\n\n# New Style\n- Use ruff.\n",
        encoding="utf-8",
    )
    skills2 = load_skills(ws, global_skills_dir=tmp_path / "empty_global")
    assert skills2[0].source_hash != old_hash
    assert "Use ruff" in skills2[0].compact


def test_serve_skills_endpoint(tmp_path: Path) -> None:
    sdir = tmp_path / ".butter" / "skills" / "demo"
    sdir.mkdir(parents=True)
    (sdir / "SKILL.md").write_text(
        "---\nname: demo\ntriggers: [demo]\n---\n\n## compact\n- Demo.\n",
        encoding="utf-8",
    )
    state = ServeState(_FakeAgent(tmp_path))
    srv = create_serve_server(state, host="127.0.0.1", port=0)
    port = srv.server_address[1]
    t = Thread(target=srv.serve_forever, daemon=True)
    t.start()
    try:
        req = urllib.request.Request(
            f"http://127.0.0.1:{port}/skills",
            headers={"Authorization": f"Bearer {state.token}"},
        )
        res = json.loads(urllib.request.urlopen(req).read().decode())
        assert [s["name"] for s in res["skills"]] == ["demo"]
    finally:
        srv.shutdown()
        srv.server_close()
        state.close()
