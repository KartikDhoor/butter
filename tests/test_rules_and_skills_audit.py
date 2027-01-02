"""Tests for Block 13F: Rules & Skills audit, built-in small skills, and token table."""

from __future__ import annotations

from pathlib import Path

from butter.agent.budget import compute_context_budget
from butter.agent.prompts import estimate_tokens
from butter.cli import build_agent, main
from butter.core import Message
from butter.providers.base import ChatResponse, Provider
from butter.rules.loader import RulesLoader, compute_rules_budget, render_feature_rules
from butter.skills.loader import load_skills, select_skills_for_prompt


class _MockProv(Provider):
    def __init__(self, name: str, model: str) -> None:
        self.name = name
        self.model = model

    def chat(self, *args, **kwargs):
        return ChatResponse(message=Message(role="assistant", content="ok"))


def test_doctor_context_cli(tmp_path: Path, capsys) -> None:
    rc = main(["--workspace", str(tmp_path), "doctor", "context"])
    assert rc == 0
    out = capsys.readouterr().out
    assert "Context Budget" in out
    assert "System prompt" in out
    assert "Tool definitions" in out


def test_rules_audit_across_windows_and_priorities(tmp_path: Path) -> None:
    p_dir = tmp_path / ".butter" / "rules"
    p_dir.mkdir(parents=True)
    (p_dir / "py-only.md").write_text(
        '---\nname: py-only\napplies_to: ["*.py"]\npriority: 80\n---\nUse type hints.',
        encoding="utf-8",
    )
    (p_dir / "low-prio.md").write_text(
        "---\nname: low-prio\npriority: 5\n---\n" + ("Filler rule text. " * 55),
        encoding="utf-8",
    )

    for win in (4096, 6144, 8192, 32768):
        loader = RulesLoader(
            workspace_root=tmp_path,
            global_rules_dir=tmp_path / "no_global",
            budget_tokens=compute_rules_budget(win),
        )
        txt, rep = loader.render(touched_paths=[], lean=(win <= 6144))
        assert rep.total_tokens <= rep.budget_tokens
        assert "Use type hints." not in txt
        # Precedence dropping on tiny window drops default rule before project rules
        if win == 4096:
            dropped_names = {d.rule.name for d in rep.dropped}
            assert "butter-small-model-defaults" in dropped_names

        txt_py, _ = loader.render(touched_paths=["app.py"], lean=(win <= 6144))
        if win >= 6144:
            assert "Use type hints." in txt_py


def test_builtin_small_skills_and_tiers(tmp_path: Path) -> None:
    skills = load_skills(tmp_path, global_skills_dir=tmp_path / "no_global")
    names = {s.name for s in skills}
    assert {"write-and-run-tests", "safe-edit", "find-in-repo"}.issubset(names)

    for sk in skills:
        if sk.name in {"write-and-run-tests", "safe-edit", "find-in-repo"}:
            assert estimate_tokens(sk.compact) < 120

    meta_3b, blk_3b = select_skills_for_prompt(
        skills, "Please write pytest tests for calc.py", window_tokens=6144
    )
    assert meta_3b and meta_3b[0]["tier"] == "compact"
    assert 'tier="compact"' in blk_3b

    meta_cloud, blk_cloud = select_skills_for_prompt(
        skills, "Please write pytest tests for calc.py", window_tokens=65536
    )
    assert meta_cloud and meta_cloud[0]["tier"] == "full"
    assert 'tier="full"' in blk_cloud

    # Under 5k caps to at most 1 skill
    meta_4k, _ = select_skills_for_prompt(
        skills, "find and edit and write pytest tests", window_tokens=4096
    )
    assert len(meta_4k) <= 1


def test_conditional_feature_rules_and_token_table(tmp_path: Path) -> None:
    assert render_feature_rules() == ""
    both = render_feature_rules(has_attachments=True, has_search=True)
    assert estimate_tokens(both) <= 75

    # Measured token table for 3B (6144), 7B (8192), 32B (16384), cloud (65536)
    configs = [
        ("ollama", "qwen2.5-coder:3b", 6144),
        ("ollama", "qwen2.5-coder:7b", 8192),
        ("ollama", "qwen2.5-coder:32b", 16384),
        ("gemini", "gemini-2.5-flash", 65536),
    ]
    rows: dict[tuple[str, int], int] = {}
    for prov, mod, win in configs:
        ag = build_agent(
            model=mod,
            provider_name=prov,
            provider=_MockProv(prov, mod),
            workspace_path=tmp_path,
        )
        rep = compute_context_budget(ag, window_tokens=win)
        z = {item.name: item.used_tokens for item in rep.zones}
        rows[(mod, win)] = z["System prompt"] + z["Rules"] + z["Tool definitions"]

    assert rows[("qwen2.5-coder:3b", 6144)] < 1200
    assert rows[("qwen2.5-coder:7b", 8192)] < 2000
    assert rows[("gemini-2.5-flash", 65536)] > rows[("qwen2.5-coder:3b", 6144)]
