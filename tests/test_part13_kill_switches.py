"""Tests for Block 13K: feature kill switches in config.toml."""

from __future__ import annotations

from pathlib import Path

from butter.attachments.policy import load_feature_kill_switches


def test_feature_kill_switches_defaults_and_overrides(tmp_path: Path) -> None:
    missing = tmp_path / "missing.toml"
    d = load_feature_kill_switches(missing)
    assert d.attachments_enabled is True
    assert d.mcp_enabled is True
    assert d.search_chain == ("searxng", "ddgs", "tavily", "exa")

    cfg = tmp_path / "config.toml"
    cfg.write_text(
        '[attachments]\nenabled = false\n\n[mcp]\nenabled = false\n\n'
        '[web]\nsearch_chain = ["ddgs"]\n',
        encoding="utf-8",
    )
    ov = load_feature_kill_switches(cfg)
    assert ov.attachments_enabled is False
    assert ov.mcp_enabled is False
    assert ov.search_chain == ("ddgs",)
