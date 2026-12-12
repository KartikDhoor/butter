"""Tests for rules discovery, front matter, precedence, budget, and /rules (Session 3.2)."""

from __future__ import annotations

import io
import os
from pathlib import Path

import pytest

from butter.cli import build_agent, handle_rules_command, run_interactive_chat
from butter.providers import FakeProvider
from butter.rules import RulesLoader, format_rules_report, parse_front_matter


def test_parse_front_matter_and_plain_markdown() -> None:
    """parse_front_matter parses YAML-like metadata and leaves plain markdown intact."""
    raw = (
        "---\n"
        "name: python-style\n"
        'applies_to: ["*.py", "tests/*.py"] # inline comment\n'
        "priority: 30 # lower runs earlier\n"
        "enabled: true\n"
        "---\n"
        "- Use type hints.\n"
    )
    meta, body = parse_front_matter(raw)
    assert meta["name"] == "python-style"
    assert meta["applies_to"] == ["*.py", "tests/*.py"]
    assert meta["priority"] == 30
    assert meta["enabled"] is True
    assert body == "- Use type hints."

    plain_meta, plain_body = parse_front_matter("- Always write tests.")
    assert plain_meta == {}
    assert plain_body == "- Always write tests."


def test_discovery_precedence_and_render_order(tmp_path: Path) -> None:
    """Rules render lowest -> highest precedence (default < global < project < session)."""
    d_dir = tmp_path / "defaults"
    g_dir = tmp_path / "global"
    ws = tmp_path / "ws"
    p_dir = ws / ".butter" / "rules"
    for d in (d_dir, g_dir, p_dir):
        d.mkdir(parents=True)

    (d_dir / "01_default.md").write_text("---\npriority: 80\n---\nDefault rule.", encoding="utf-8")
    (g_dir / "01_global.md").write_text("---\npriority: 20\n---\nGlobal rule.", encoding="utf-8")
    (p_dir / "02_b.md").write_text("---\npriority: 40\n---\nProject B.", encoding="utf-8")
    (p_dir / "01_a.md").write_text("---\npriority: 10\n---\nProject A.", encoding="utf-8")

    loader = RulesLoader(workspace_root=ws, global_rules_dir=g_dir, defaults_dir=d_dir)
    loader.add_session_rule("Session rule.", name="live-session")

    rendered, report = loader.render()
    assert [r.name for r in report.included] == [
        "01_default",
        "01_global",
        "01_a",
        "02_b",
        "live-session",
    ]
    # Higher-precedence rules appear later in the rendered prompt
    pos_default = rendered.index("Default rule.")
    pos_global = rendered.index("Global rule.")
    pos_proj_a = rendered.index("Project A.")
    pos_proj_b = rendered.index("Project B.")
    pos_session = rendered.index("Session rule.")
    assert pos_default < pos_global < pos_proj_a < pos_proj_b < pos_session


def test_applies_to_and_disabled_filtering(tmp_path: Path) -> None:
    """applies_to rules are excluded unless matching paths are touched; disabled rules drop."""
    ws = tmp_path / "ws"
    p_dir = ws / ".butter" / "rules"
    p_dir.mkdir(parents=True)

    (p_dir / "py.md").write_text(
        '---\nname: py-only\napplies_to: ["*.py"]\n---\n- Use pathlib.\n',
        encoding="utf-8",
    )
    (p_dir / "off.md").write_text(
        "---\nname: off-rule\nenabled: false\n---\n- Never active.\n",
        encoding="utf-8",
    )
    (p_dir / "always.md").write_text("- Always active.\n", encoding="utf-8")

    loader = RulesLoader(
        workspace_root=ws,
        global_rules_dir=tmp_path / "g",
        defaults_dir=tmp_path / "d",
    )

    text_no_py, rep_no_py = loader.render(touched_paths=["README.md"])
    assert [r.name for r in rep_no_py.included] == ["always"]
    assert {(d.rule.name, d.reason) for d in rep_no_py.dropped} == {
        ("py-only", "applies_to"),
        ("off-rule", "disabled"),
    }
    assert "Use pathlib" not in text_no_py

    text_with_py, rep_with_py = loader.render(touched_paths=["src/app.py"])
    assert [r.name for r in rep_with_py.included] == ["always", "py-only"]
    assert "Use pathlib" in text_with_py


def test_budget_drops_lowest_priority_conditional_first_and_warns(tmp_path: Path) -> None:
    """Exceeding rules budget drops lowest-priority applies_to rules first and warns."""
    ws = tmp_path / "ws"
    p_dir = ws / ".butter" / "rules"
    p_dir.mkdir(parents=True)

    # ~30 tokens each
    (p_dir / "cond_low.md").write_text(
        '---\nname: cond-low\napplies_to: ["*.py"]\npriority: 10\n---\n' + ("word " * 25),
        encoding="utf-8",
    )
    (p_dir / "uncond_high.md").write_text(
        "---\nname: uncond-high\npriority: 90\n---\n" + ("keep " * 15),
        encoding="utf-8",
    )

    loader = RulesLoader(
        workspace_root=ws,
        global_rules_dir=tmp_path / "g",
        defaults_dir=tmp_path / "d",
        budget_tokens=30,
    )
    _, report = loader.render(touched_paths=["main.py"])

    assert [r.name for r in report.included] == ["uncond-high"]
    assert [(d.rule.name, d.reason) for d in report.dropped] == [("cond-low", "budget")]
    assert report.warnings
    assert "cond-low" in report.warnings[0]

    formatted = format_rules_report(report)
    assert "Dropped rules:" in formatted
    assert "reason=budget" in formatted
    assert "WARNING:" in formatted


def test_mtime_cache_reloads_modified_rule_file(tmp_path: Path) -> None:
    """Editing a rule file mid-session reloads its new body on the next render()."""
    ws = tmp_path / "ws"
    p_dir = ws / ".butter" / "rules"
    p_dir.mkdir(parents=True)
    rule_file = p_dir / "style.md"
    rule_file.write_text("Version 1.", encoding="utf-8")

    loader = RulesLoader(
        workspace_root=ws,
        global_rules_dir=tmp_path / "g",
        defaults_dir=tmp_path / "d",
    )
    t1, _ = loader.render()
    assert "Version 1." in t1

    # Ensure mtime_ns advances even on coarse filesystems
    old_ns = rule_file.stat().st_mtime_ns
    rule_file.write_text("Version 2.", encoding="utf-8")
    os.utime(rule_file, ns=(old_ns + 1_000_000, old_ns + 1_000_000))

    t2, _ = loader.render()
    assert "Version 2." in t2
    assert "Version 1." not in t2


def test_rules_command_and_interactive_chat(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """/rules lists active sources, sizes, and drops; /rule adds a session rule."""
    ws = tmp_path / "ws"
    p_dir = ws / ".butter" / "rules"
    p_dir.mkdir(parents=True)
    (p_dir / "base.md").write_text("---\nname: base-rule\n---\n- Stay concise.", encoding="utf-8")
    (p_dir / "py.md").write_text(
        '---\nname: py-rule\napplies_to: ["*.py"]\n---\n- Use typing.',
        encoding="utf-8",
    )

    loader = RulesLoader(
        workspace_root=ws,
        global_rules_dir=tmp_path / "g",
        defaults_dir=tmp_path / "d",
    )
    out = io.StringIO()
    assert handle_rules_command(loader, output=out) is True
    assert "base-rule" in out.getvalue()
    assert "py-rule" in out.getvalue()
    assert "reason=applies_to" in out.getvalue()

    agent = build_agent(workspace_path=ws, provider=FakeProvider(responses=[]))
    inputs = iter(["/rule Always verify imports.", "/rules", "/exit"])
    rc = run_interactive_chat(
        agent,
        new_session=True,
        input_fn=lambda _: next(inputs),
        rules_loader=loader,
    )
    assert rc == 0
    stdout = capsys.readouterr().out
    assert "rules: 1 |" in stdout
    assert "Added session rule 'session-1'" in stdout
    assert "session-1" in stdout


def test_builtin_default_rule_pack_and_precedence(tmp_path: Path) -> None:
    """Built-in 8 small-model rules + Windows pytest rule load at lowest precedence."""
    ws = tmp_path / "ws"
    p_dir = ws / ".butter" / "rules"
    p_dir.mkdir(parents=True)
    (p_dir / "proj.md").write_text(
        "---\nname: proj-rule\n---\n- Project override.", encoding="utf-8"
    )

    loader = RulesLoader(workspace_root=ws, global_rules_dir=tmp_path / "g")
    loader.add_session_rule("- Session override.", name="sess-rule")
    rendered, report = loader.render()

    assert [r.name for r in report.included] == [
        "butter-small-model-defaults",
        "proj-rule",
        "sess-rule",
    ]
    assert "Inspect at most 1-3 files" in rendered
    assert "python -m pytest" in rendered
    assert (
        rendered.index("Inspect at most 1-3 files")
        < rendered.index("Project override.")
        < rendered.index("Session override.")
    )


def test_agent_and_main_inject_rules_into_system_prompt(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Agent.build_system_prompt() injects rendered rules and refreshes on touched .py paths."""
    from butter import cli as cli_mod
    from butter.core import Message, ToolCall

    ws = tmp_path / "ws"
    p_dir = ws / ".butter" / "rules"
    p_dir.mkdir(parents=True)
    (ws / "app.py").write_text("x = 1\n", encoding="utf-8")
    (p_dir / "py.md").write_text(
        '---\nname: py-hint\napplies_to: ["*.py"]\n---\n- Always type-annotate app.py.',
        encoding="utf-8",
    )

    provider = FakeProvider(
        responses=[
            Message(
                role="assistant",
                content="",
                tool_calls=[ToolCall(id="c1", name="read_file", arguments={"path": "app.py"})],
            ),
            Message(role="assistant", content="Read app.py."),
        ]
    )
    loader = RulesLoader(workspace_root=ws, global_rules_dir=tmp_path / "g")
    agent = build_agent(workspace_path=ws, provider=provider, rules_loader=loader)

    # Before touching app.py, default rules are injected but py-hint is not
    initial_prompt = agent.build_system_prompt()
    assert (
        "butter-small-model-defaults" in initial_prompt
        or "Inspect at most 1-3 files" in initial_prompt
    )
    assert "Always type-annotate app.py." not in initial_prompt

    res = agent.run("Read app.py")
    assert res.finish_reason == "done"
    assert "Always type-annotate app.py." in agent.messages[0].content

    # Through main() + /rule + /rules
    inputs = iter(["/rule Keep diffs minimal.", "/rules", "exit"])
    monkeypatch.setattr("builtins.input", lambda _prompt="": next(inputs))
    rc = cli_mod.main(["--workspace", str(ws), "chat"])
    assert rc == 0
    out = capsys.readouterr().out
    assert "butter-small-model-defaults" in out
    assert "Added session rule 'session-1'" in out


def test_cline_compat_agents_md_and_clinerules_folder_and_file(tmp_path: Path) -> None:
    """AGENTS.md and .clinerules (file or folder) load only when .butter/rules/ is absent."""
    ws = tmp_path / "ws"
    (ws / ".clinerules").mkdir(parents=True)
    (ws / ".clinerules" / "01_cline.md").write_text("- Cline folder rule.", encoding="utf-8")
    (ws / "AGENTS.md").write_text("- Agents MD rule.", encoding="utf-8")

    loader = RulesLoader(workspace_root=ws, global_rules_dir=tmp_path / "g")
    rendered, report = loader.render()

    assert [r.name for r in report.included] == [
        "butter-small-model-defaults",
        "01_cline",
        "AGENTS",
    ]
    assert report.compat_sources == [".clinerules/", "AGENTS.md"]
    assert rendered.index("Cline folder rule.") < rendered.index("Agents MD rule.")

    # Adding .butter/rules/*.md disables compat fallback
    (ws / ".butter" / "rules").mkdir(parents=True)
    (ws / ".butter" / "rules" / "butter.md").write_text("- Native Butter rule.", encoding="utf-8")
    rendered_native, report_native = loader.render()
    assert report_native.compat_sources == []
    assert "Native Butter rule." in rendered_native
    assert "Cline folder rule." not in rendered_native
    assert "Agents MD rule." not in rendered_native

    # Single-file .clinerules works too
    ws2 = tmp_path / "ws2"
    ws2.mkdir()
    (ws2 / ".clinerules").write_text("- Single file clinerules.", encoding="utf-8")
    loader2 = RulesLoader(workspace_root=ws2, global_rules_dir=tmp_path / "g")
    rendered2, report2 = loader2.render()
    assert report2.compat_sources == [".clinerules"]
    assert "Single file clinerules." in rendered2


def test_main_banner_note_and_rules_command_for_cline_compat(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """main() prints compatibility banner note and /rules lists compat sources."""
    from butter import cli as cli_mod

    ws = tmp_path / "ws"
    (ws / ".clinerules").mkdir(parents=True)
    (ws / ".clinerules" / "style.md").write_text("- Use dataclasses.", encoding="utf-8")
    (ws / "AGENTS.md").write_text("- Always run tests.", encoding="utf-8")

    inputs = iter(["/rules", "exit"])
    monkeypatch.setattr("builtins.input", lambda _prompt="": next(inputs))
    rc = cli_mod.main(["--workspace", str(ws), "chat"])
    assert rc == 0

    out = capsys.readouterr().out
    assert "Loaded compatibility rules from .clinerules/, AGENTS.md" in out
    assert "Compat: loaded .clinerules/, AGENTS.md" in out
    assert "Use dataclasses" in out or "style" in out
    assert "AGENTS" in out
