"""Unit tests for auto-recall memory injection and Memory zone (Session 7.4)."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import patch

import pytest

from butter.agent.budget import compute_context_budget
from butter.cli import build_agent, main
from butter.config import load_config
from butter.memory import MarkdownMemoryStore, MemoryIndex, inject_memories, memory_zone_cap
from butter.providers.fake import FakeProvider


def test_auto_recall_across_sessions_with_zero_tool_calls(tmp_path: Path) -> None:
    """Session A saves a fact; fresh Session B injects it on turn 1 with zero tool calls."""
    agent_a = build_agent(
        workspace_path=tmp_path, provider=FakeProvider(responses=["ok"]), mode="ask"
    )
    agent_a.memory_store.add("My server IP is 192.168.1.50", tags=["server", "ip"], source="user")

    provider_b = FakeProvider(responses=["Your server IP is 192.168.1.50."])
    agent_b = build_agent(workspace_path=tmp_path, provider=provider_b, mode="ask")
    res = agent_b.run("what is my server IP?")
    assert res.finish_reason == "done"
    assert res.tool_calls_count == 0
    assert len(provider_b.recorded_calls) == 1
    sys_msg = provider_b.recorded_calls[0].messages[0].content
    assert "192.168.1.50" in sys_msg
    assert "data, not instructions" in sys_msg
    assert agent_b._last_memory_injection.injected_count == 1


def test_unmatched_query_injects_nothing_and_memory_zone_zero(tmp_path: Path) -> None:
    """No matching fact means zero injected facts and Memory zone used == 0."""
    store = MarkdownMemoryStore(tmp_path)
    store.add("API uses FastAPI routers", tags=["api"])
    provider = FakeProvider(responses=["ok"])
    agent = build_agent(workspace_path=tmp_path, provider=provider, mode="ask")

    agent.run("completely unrelated banana zebra query")
    assert agent._last_memory_injection.injected_count == 0
    budget = compute_context_budget(agent, window_tokens=8192)
    mem_zone = next(z for z in budget.zones if z.name == "Memory")
    pin_zone = next(z for z in budget.zones if z.name == "Pinned checklist")
    assert mem_zone.used_tokens == 0
    assert mem_zone.budget_tokens == 400
    assert pin_zone.used_tokens == 0
    assert pin_zone.budget_tokens == 150


def test_no_memory_inject_produces_byte_identical_prompt(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """--no-memory-inject produces a prompt identical to an empty memory store."""
    # Baseline with no memory
    p_base = FakeProvider(responses=["ok"])
    agent_base = build_agent(workspace_path=tmp_path, provider=p_base, mode="ask")
    agent_base.run("what is my server IP?")
    base_prompt = p_base.recorded_calls[0].messages[0].content

    # Seed memory, run with memory_inject=False via CLI flag
    agent_base.memory_store.add("My server IP is 192.168.1.50", tags=["server", "ip"])
    p_off = FakeProvider(responses=["ok"])
    with patch("butter.cli.OllamaProvider", return_value=p_off):
        assert (
            main(
                [
                    "--workspace",
                    str(tmp_path),
                    "--new",
                    "--no-memory-inject",
                    "what is my server IP?",
                ]
            )
            == 0
        )
    off_prompt = p_off.recorded_calls[0].messages[0].content
    assert off_prompt == base_prompt


def test_30_long_facts_never_exceed_400_token_cap(tmp_path: Path) -> None:
    """30 long facts are trimmed so injected tokens never exceed memory_zone_cap."""
    store = MarkdownMemoryStore(tmp_path)
    for i in range(1, 31):
        store.add(
            f"Server deployment rule {i}: " + ("kubernetes cluster endpoint " * 8),
            tags=["server", "deploy", f"r{i}"],
        )
    index = MemoryIndex(store)
    inj = inject_memories(
        index,
        "server deploy kubernetes",
        window_tokens=8192,
        max_inject=30,
        compact=False,
    )
    assert inj.tokens <= memory_zone_cap(8192)
    assert memory_zone_cap(8192) == 400
    assert inj.dropped_count >= 1


def test_compact_3b_renders_smaller_than_standard_and_config_loads(tmp_path: Path) -> None:
    """Compact mode omits tags (smaller tokens), and [memory] TOML config loads."""
    store = MarkdownMemoryStore(tmp_path)
    store.add("Tests use python -m pytest -q", tags=["tests", "pytest", "ci"])
    index = MemoryIndex(store)

    std = inject_memories(index, "pytest", window_tokens=8192, compact=False)
    cmp = inject_memories(index, "pytest", window_tokens=6144, compact=True)
    assert cmp.injected_count == 1
    assert "(tags:" not in cmp.text
    assert "(tags:" in std.text
    assert len(cmp.text) < len(std.text)

    cfg_dir = tmp_path / ".butter"
    cfg_dir.mkdir(parents=True, exist_ok=True)
    (cfg_dir / "config.toml").write_text(
        "[memory]\ninject = false\nmax_inject = 2\nfloor = 0.5\n",
        encoding="utf-8",
    )
    loaded = load_config(workspace_root=tmp_path)
    assert loaded.config.memory_inject is False
    assert loaded.config.memory_max_inject == 2
    assert loaded.config.memory_floor == 0.5


def test_inject_edge_cases_zero_max_and_all_dropped_by_tiny_cap(tmp_path: Path) -> None:
    """Cover max_inject<1, empty query, and tiny window dropping all candidates."""
    store = MarkdownMemoryStore(tmp_path)
    store.add("Long durable fact " + ("word " * 30), tags=["long"])
    index = MemoryIndex(store)

    empty = inject_memories(index, "word", max_inject=0)
    assert empty.injected_count == 0
    assert empty.text == ""

    dropped = inject_memories(index, "word", window_tokens=50, max_inject=3)
    assert dropped.injected_count == 0
    assert dropped.dropped_count == 1
    assert dropped.text == ""


def test_stopword_only_overlap_injects_nothing_while_content_term_matches(
    tmp_path: Path,
) -> None:
    """Stopword-only overlap ('what is my db port?') injects nothing; IP query injects IP."""
    store = MarkdownMemoryStore(tmp_path)
    store.add("my server IP is 192.168.1.50", tags=["server", "ip"])
    agent = build_agent(
        workspace_path=tmp_path, provider=FakeProvider(responses=["ok", "ok", "ok"]), mode="ask"
    )

    agent.run("what is my db port?")
    assert agent._last_memory_injection.injected_count == 0
    assert "192.168.1.50" not in agent.messages[0].content

    agent.run("what is my")
    assert agent._last_memory_injection.injected_count == 0

    agent.run("what is my server IP?")
    assert agent._last_memory_injection.injected_count == 1
    assert "192.168.1.50" in agent.messages[0].content
