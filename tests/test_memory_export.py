"""Tests for the one-way Continue rules export (Session 7.19)."""

from __future__ import annotations

from pathlib import Path

import pytest

from butter.agent.prompts import estimate_tokens
from butter.cli import main
from butter.memory.export import (
    CONTINUE_RULES_RELATIVE,
    MAX_EXPORT_TOKENS,
    export_continue_rules,
    format_continue_rules,
    is_exportable,
    is_private,
    select_export_facts,
)
from butter.memory.store import MarkdownMemoryStore


def _store(tmp_path: Path) -> MarkdownMemoryStore:
    return MarkdownMemoryStore(tmp_path / "ws")


def test_stable_tag_and_hits_are_exportable(tmp_path: Path) -> None:
    store = _store(tmp_path)
    stable = store.add("Deploys use pm2 on host 10.0.0.7", tags=["stable", "server"])
    hot = store.add("Tests run with pytest -q")
    for _ in range(3):
        store.record_hit(hot.id)
    fresh = store.add("API uses FastAPI routers per resource")

    facts = store.list()
    assert is_exportable(stable) is True
    assert is_exportable(store.get(hot.id)) is True  # type: ignore[arg-type]
    assert is_exportable(fresh) is False

    selected = select_export_facts(facts)
    assert [fact.id for fact in selected] == [stable.id, hot.id]
    assert fresh.id not in [fact.id for fact in selected]


def test_private_facts_are_never_exported(tmp_path: Path) -> None:
    store = _store(tmp_path)
    private = store.add("Server password hint lives in vault", tags=["stable", "private"])
    public = store.add("Build uses pnpm", tags=["stable"])
    assert is_private(private) is True
    assert is_exportable(private) is False

    result = export_continue_rules(store, tmp_path / "ws")
    assert private.text not in result.text
    assert public.text in result.text
    assert result.fact_count == 1
    assert result.skipped_private == 1
    assert "vault" not in (tmp_path / "ws" / CONTINUE_RULES_RELATIVE).read_text(encoding="utf-8")


def test_export_writes_markdown_under_the_cap(tmp_path: Path) -> None:
    store = _store(tmp_path)
    for i in range(40):
        store.add(f"Stable fact number {i} about the project layout " + "x" * 60, tags=["stable"])
    result = export_continue_rules(store, tmp_path / "ws")

    path = tmp_path / "ws" / CONTINUE_RULES_RELATIVE
    text = path.read_text(encoding="utf-8")
    assert text == result.text
    assert text.startswith("# Butter memory export")
    assert "butter memory export --continue" in text
    assert estimate_tokens(text) <= MAX_EXPORT_TOKENS
    assert result.fact_count > 0
    assert result.skipped_cap > 0
    assert text.count("\n- ") == result.fact_count


def test_export_with_no_stable_facts_writes_placeholder(tmp_path: Path) -> None:
    store = _store(tmp_path)
    store.add("Just a fresh fact")
    result = export_continue_rules(store, tmp_path / "ws")
    assert result.fact_count == 0
    assert "No stable facts to export yet." in result.text
    assert (tmp_path / "ws" / CONTINUE_RULES_RELATIVE).is_file()


def test_selection_order_prefers_stable_then_hits(tmp_path: Path) -> None:
    store = _store(tmp_path)
    hot = store.add("Hot fact")
    for _ in range(5):
        store.record_hit(hot.id)
    cool = store.add("Three-hit fact")
    for _ in range(3):
        store.record_hit(cool.id)
    tagged = store.add("Tagged fact", tags=["stable"])

    selected = select_export_facts(store.list())
    assert [fact.id for fact in selected] == [tagged.id, hot.id, cool.id]


def test_format_continue_rules_reports_dropped_facts(tmp_path: Path) -> None:
    store = _store(tmp_path)
    for i in range(5):
        store.add(f"Fact {i} " + "y" * 200, tags=["stable"])
    facts = store.list()
    text, kept, dropped = format_continue_rules(facts, max_tokens=80)
    assert dropped == len(facts) - len(kept)
    assert estimate_tokens(text) <= 80
    assert len(kept) <= 1


def test_export_respects_custom_output_path(tmp_path: Path) -> None:
    store = _store(tmp_path)
    store.add("Stable fact", tags=["stable"])
    target = tmp_path / "custom" / "rules.md"
    result = export_continue_rules(store, tmp_path / "ws", output_path=target)
    assert result.path == target
    assert target.is_file()


def test_export_without_workspace_uses_store_root(tmp_path: Path) -> None:
    store = _store(tmp_path)
    store.add("Stable fact", tags=["stable"])
    result = export_continue_rules(store)
    assert result.path == tmp_path / "ws" / CONTINUE_RULES_RELATIVE


def test_cli_memory_export_continue(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    store = _store(tmp_path)
    store.add("Deploys use pm2", tags=["stable"])
    store.add("Never exported", tags=["private"])

    assert main(["--workspace", str(tmp_path / "ws"), "memory", "export", "--continue"]) == 0
    out = capsys.readouterr().out
    assert "Wrote 1 stable fact(s)" in out
    assert "Skipped 1 private fact(s)" in out
    assert (tmp_path / "ws" / CONTINUE_RULES_RELATIVE).is_file()


def test_cli_memory_export_requires_continue_flag(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert main(["--workspace", str(tmp_path), "memory", "export"]) == 2
    assert "Usage: butter memory export --continue" in capsys.readouterr().out
    assert main(["--workspace", str(tmp_path), "memory", "bogus"]) == 2
    assert "Usage: butter memory" in capsys.readouterr().out
    assert main(["--workspace", str(tmp_path), "memory"]) == 2


def test_cli_memory_export_help_exits_zero(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert main(["--workspace", str(tmp_path), "memory", "help"]) == 0
    assert "butter memory export --continue" in capsys.readouterr().out


def test_cli_memory_export_with_out_flag(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    store = _store(tmp_path)
    store.add("Stable fact", tags=["stable"])
    target = tmp_path / "elsewhere" / "butter-memory.md"
    code = main(
        [
            "--workspace",
            str(tmp_path / "ws"),
            "memory",
            "export",
            "--continue",
            "--out",
            str(target),
        ]
    )
    assert code == 0
    assert target.is_file()
    assert "[memory] Wrote 1 stable fact(s)" in capsys.readouterr().out


def test_export_skips_cap_and_reports(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    store = _store(tmp_path)
    for i in range(30):
        store.add(f"Stable fact {i} " + "z" * 80, tags=["stable"])
    code = main(["--workspace", str(tmp_path / "ws"), "memory", "export", "--continue"])
    assert code == 0
    out = capsys.readouterr().out
    assert "left out: export cap" in out
