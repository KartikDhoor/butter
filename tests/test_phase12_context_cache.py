"""Tests for Part 12 ModelProfile, cache-ordered prompts, RepoMap, and SafeWorktreeManager."""

from __future__ import annotations

import subprocess
from pathlib import Path

from butter.agent.profiles import (
    PlanStateTracker,
    build_cache_ordered_prompt,
    build_repo_map,
    build_static_prefix,
    detect_runtime_preflight,
    resolve_model_profile,
)
from butter.tools.worktree import SafeWorktreeManager


def test_model_profile_defaults_and_overrides(tmp_path: Path) -> None:
    cfg = tmp_path / "config.toml"
    cfg.write_text(
        '[models."ollama:qwen2.5-coder:3b"]\n'
        "compact_at_ratio = 0.60\n"
        "repo_map_budget_tokens = 350\n",
        encoding="utf-8",
    )
    local = resolve_model_profile("ollama", "qwen2.5-coder:3b", num_ctx=4096, config_path=cfg)
    assert local.effective_window_tokens == 4096
    assert local.compact_at_ratio == 0.60
    assert local.repo_map_budget_tokens == 350
    assert local.supports_prompt_cache is False

    ds = resolve_model_profile("deepseek", "deepseek-chat", config_path=cfg)
    assert ds.supports_prompt_cache is True
    assert ds.compact_at_ratio == 0.85
    assert ds.effective_window_tokens >= 65536


def test_cache_prefix_byte_identical_between_steps(tmp_path: Path) -> None:
    (tmp_path / "calc.py").write_text("def add(a, b):\n    return a + b\n", encoding="utf-8")
    rmap = build_repo_map(tmp_path, focus_paths=("calc.py",), budget_tokens=400)
    rt = detect_runtime_preflight(tmp_path)
    rules_a = [
        {"name": "z-rule", "priority": 50, "text": "Use types", "enabled": True},
        {"name": "a-rule", "priority": 10, "text": "Write tests", "enabled": True},
    ]
    rules_b = list(reversed(rules_a))
    skills_a = [
        {"name": "tdd", "text": "Write tests first."},
        {"name": "lint", "text": "Run ruff."},
    ]
    skills_b = list(reversed(skills_a))

    p1 = build_static_prefix(
        system_prompt="You are Butter.",
        tools_block="<tools>read_file, write_file</tools>",
        rules=rules_a,
        skills=skills_a,
        repo_map=rmap,
        runtime_block=rt,
    )
    p2 = build_static_prefix(
        system_prompt="You are Butter.",
        tools_block="<tools>read_file, write_file</tools>",
        rules=rules_b,
        skills=skills_b,
        repo_map=rmap,
        runtime_block=rt,
    )
    assert p1 == p2

    tracker = PlanStateTracker()
    full_step1 = build_cache_ordered_prompt(
        static_prefix=p1,
        plan_state=tracker.render(budget_tokens=200),
        attached_files="",
        user_message="Step 1: create calc.py",
    )
    tracker.record_write("calc.py", created=True)
    full_step2 = build_cache_ordered_prompt(
        static_prefix=p2,
        plan_state=tracker.render(budget_tokens=200),
        attached_files="<file>calc.py</file>",
        user_message="Step 2: test calc.py",
    )
    assert full_step1.startswith(p1)
    assert full_step2.startswith(p1)
    assert "<plan_state>created=calc.py</plan_state>" in full_step2


def test_safe_worktree_discard_and_merge(tmp_path: Path) -> None:
    subprocess.run(["git", "init"], cwd=str(tmp_path), check=True, capture_output=True)
    subprocess.run(
        ["git", "config", "user.email", "test@example.com"],
        cwd=str(tmp_path),
        check=True,
        capture_output=True,
    )
    subprocess.run(
        ["git", "config", "user.name", "Tester"],
        cwd=str(tmp_path),
        check=True,
        capture_output=True,
    )
    (tmp_path / "main.py").write_text("x = 1\n", encoding="utf-8")
    subprocess.run(["git", "add", "."], cwd=str(tmp_path), check=True, capture_output=True)
    subprocess.run(
        ["git", "commit", "-m", "init"], cwd=str(tmp_path), check=True, capture_output=True
    )

    wt = SafeWorktreeManager(tmp_path, session_id="s_wt")
    wt_dir = wt.create()
    (wt_dir / "main.py").write_text("x = 2\n", encoding="utf-8")
    assert (tmp_path / "main.py").read_text(encoding="utf-8") == "x = 1\n"
    merged = wt.merge_back()
    assert "main.py" in merged
    assert (tmp_path / "main.py").read_text(encoding="utf-8") == "x = 2\n"
