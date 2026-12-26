"""Unit tests for memory hygiene (Session 7.5)."""

from __future__ import annotations

from datetime import datetime
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest

from butter.agent.prompts import estimate_tokens
from butter.cli import _agent_status_footer, build_agent, main
from butter.config import load_config
from butter.core import Message, ToolCall
from butter.memory import (
    MISSING_TEXT_ERROR,
    ONE_WORD_ERROR,
    SAVE_LIMIT_MESSAGE,
    Fact,
    HitTracker,
    MarkdownMemoryStore,
    MemoryIndex,
    MemorySearchResult,
    find_prune_items,
    footer_warning,
    inject_memories,
    rank_score,
    relevance_from_bm25,
    rerank_results,
    soft_cap_warning,
)
from butter.memory.store import format_fact_file
from butter.providers.fake import FakeProvider

NOW = datetime(2027, 3, 19, 12, 0, 0)


def _write_fact(
    store: MarkdownMemoryStore,
    fact_id: int,
    text: str,
    *,
    tags: tuple[str, ...] = (),
    created: str = "2027-03-19T00:00:00",
    updated: str = "2027-03-19T00:00:00",
    hits: int = 0,
    last_used: str = "",
) -> Path:
    store.memory_dir.mkdir(parents=True, exist_ok=True)
    fact = Fact(
        id=fact_id,
        text=text,
        created=created,
        updated=updated,
        source="user",
        tags=tags,
        hits=hits,
        last_used=last_used,
    )
    target = store.memory_dir / f"{fact_id:04d}-fact.md"
    target.write_text(format_fact_file(fact), encoding="utf-8")
    return target


def _tool_msg(call_id: str, text: str) -> Message:
    return Message(
        role="assistant",
        content="",
        tool_calls=[
            ToolCall(
                id=call_id,
                name="memory",
                arguments={"operation": "remember", "text": text, "tags": ["note"]},
            )
        ],
    )


def test_fourth_remember_fails_before_permission_prompt_and_counter_resets(
    tmp_path: Path,
) -> None:
    """Saves 1-3 prompt; the 4th fails before prompting; a new task resets the counter."""
    prompts: list[Any] = []

    def _prompt(ask: Any) -> str:
        prompts.append(ask)
        return "y"

    provider = FakeProvider(
        responses=[
            Message(
                role="assistant",
                content="",
                tool_calls=[
                    ToolCall(
                        id=f"r{i}",
                        name="memory",
                        arguments={
                            "operation": "remember",
                            "text": f"Durable fact number {i}",
                            "tags": ["note"],
                        },
                    )
                    for i in range(1, 5)
                ],
            ),
            "Done.",
            _tool_msg("r5", "Durable fact after reset"),
            "Done again.",
        ]
    )
    agent = build_agent(
        workspace_path=tmp_path,
        provider=provider,
        mode="ask",
        prompt_fn=_prompt,
    )
    result = agent.run("save four facts")
    tool_results = [m for m in result.messages if m.role == "tool"]
    assert len(tool_results) == 4
    assert len(prompts) == 3
    assert "memory save limit for this task" in tool_results[3].content
    assert SAVE_LIMIT_MESSAGE in tool_results[3].content
    assert "do not retry" in tool_results[3].content
    assert "tell the user which facts were not saved" in tool_results[3].content
    assert len(agent.memory_store.list()) == 3

    # A new user prompt resets the counter: the 4th attempt on a new task can prompt.
    agent.run("save one more fact")
    assert len(prompts) == 4
    assert len(agent.memory_store.list()) == 4


def test_one_word_remember_is_rejected_without_using_a_save_slot(
    tmp_path: Path,
) -> None:
    """Bare values are rejected before any prompt and do not consume a save slot."""
    prompts: list[Any] = []

    def _prompt(ask: Any) -> str:
        prompts.append(ask)
        return "y"

    first = ["vim", "My editor is vim", "My shell is pwsh", "My OS is Windows 11"]
    provider = FakeProvider(
        responses=[
            Message(
                role="assistant",
                content="",
                tool_calls=[
                    ToolCall(
                        id=f"r{i}",
                        name="memory",
                        arguments={"operation": "remember", "text": t, "tags": ["note"]},
                    )
                    for i, t in enumerate(first, start=1)
                ],
            ),
            Message(
                role="assistant",
                content="",
                tool_calls=[
                    ToolCall(
                        id="r5",
                        name="memory",
                        arguments={
                            "operation": "remember",
                            "text": "Extra fact",
                            "tags": ["note"],
                        },
                    )
                ],
            ),
            "Done.",
        ]
    )
    agent = build_agent(
        workspace_path=tmp_path,
        provider=provider,
        mode="ask",
        prompt_fn=_prompt,
    )
    result = agent.run("save facts")
    tool_results = [m for m in result.messages if m.role == "tool"]
    assert len(prompts) == 3  # invalid word: no prompt, no slot; 3 valid saves
    assert "full self-contained sentence" in tool_results[0].content
    assert SAVE_LIMIT_MESSAGE in tool_results[4].content
    saved = [f.text for f in agent.memory_store.list()]
    assert saved == ["My editor is vim", "My shell is pwsh", "My OS is Windows 11"]

    # A direct tool call also rejects a bare one-word value.
    direct = agent.executor.run(
        ToolCall(
            id="d1",
            name="memory",
            arguments={"operation": "remember", "text": "pwsh", "tags": ["shell"]},
        )
    )
    assert not direct.ok
    assert "full self-contained sentence" in direct.output
    assert len(agent.memory_store.list()) == 3


def test_footer_count_is_cached_and_invalidated_on_memory_changes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Footer count reads the store once and refreshes after a memory add/forget."""
    agent = build_agent(
        workspace_path=tmp_path,
        provider=FakeProvider(responses=["ok"]),
        prompt_fn=lambda _ask: "y",
    )
    calls = 0
    original_list = agent.memory_store.list

    def _counting_list() -> list[Fact]:
        nonlocal calls
        calls += 1
        return original_list()

    monkeypatch.setattr(agent.memory_store, "list", _counting_list)
    _agent_status_footer(agent)
    _agent_status_footer(agent)
    assert calls == 1

    added = agent.executor.run(
        ToolCall(
            id="m1",
            name="memory",
            arguments={
                "operation": "remember",
                "text": "My editor is vim",
                "tags": ["editor"],
            },
        )
    )
    assert added.ok
    _agent_status_footer(agent)
    assert calls == 2
    _agent_status_footer(agent)
    assert calls == 2

    forgotten = agent.executor.run(
        ToolCall(
            id="m2",
            name="memory",
            arguments={"operation": "forget", "id": 1},
        )
    )
    assert forgotten.ok
    _agent_status_footer(agent)
    assert calls == 3


def test_all_remember_attempts_count_even_denied_ones(tmp_path: Path) -> None:
    """A denied attempt counts toward the 3-save limit and is not saved."""
    prompts: list[Any] = []

    def _prompt(ask: Any) -> str:
        prompts.append(ask)
        return "n" if len(prompts) == 1 else "y"

    provider = FakeProvider(
        responses=[
            Message(
                role="assistant",
                content="",
                tool_calls=[
                    ToolCall(
                        id=f"r{i}",
                        name="memory",
                        arguments={
                            "operation": "remember",
                            "text": f"Attempt fact {i}",
                            "tags": ["note"],
                        },
                    )
                    for i in range(1, 5)
                ],
            ),
            "Done.",
        ]
    )
    agent = build_agent(
        workspace_path=tmp_path,
        provider=provider,
        mode="ask",
        prompt_fn=_prompt,
    )
    result = agent.run("try four saves")
    tool_results = [m for m in result.messages if m.role == "tool"]
    assert len(prompts) == 3  # denied prompt + 2 allowed prompts, 4th blocked early
    assert "memory save limit for this task" in tool_results[3].content
    saved = [f.text for f in agent.memory_store.list()]
    assert saved == ["Attempt fact 2", "Attempt fact 3"]


def test_hit_tracker_once_per_task_flushes_atomic_and_rereads_before_write(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Hits are buffered once per fact per task; flush re-reads current front matter."""
    store = MarkdownMemoryStore(tmp_path)
    _write_fact(store, 1, "My server IP is 192.168.1.50", hits=5)
    writes: list[Path] = []
    import butter.memory.store as store_mod

    original = store_mod._atomic_write_text

    def _count_writes(path: Path, content: str) -> None:
        writes.append(path)
        original(path, content)

    monkeypatch.setattr(store_mod, "_atomic_write_text", _count_writes)
    tracker = HitTracker(store, now_fn=lambda: "2027-03-19T12:00:00")
    tracker.begin_task()
    tracker.mark(1)
    tracker.mark(1)
    tracker.mark(1)
    assert tracker.pending_ids == (1,)
    assert tracker.flush() == 1
    assert len(writes) == 1  # one write, not three
    loaded = store.get(1)
    assert loaded is not None
    assert loaded.hits == 6  # re-read 5 from disk, then +1
    assert loaded.last_used == "2027-03-19T12:00:00"
    assert loaded.updated == "2027-03-19T00:00:00"  # record_hit keeps updated
    # Nothing changed since the last flush: no new writes.
    assert tracker.flush() == 0
    assert len(writes) == 1


def test_agent_flushes_hits_in_finally_after_provider_error(tmp_path: Path) -> None:
    """Injected facts get one hit even when the task raises in the provider call."""
    store = MarkdownMemoryStore(tmp_path)
    store.add("My server IP is 192.168.1.50", tags=["server", "ip"])
    agent = build_agent(workspace_path=tmp_path, provider=FakeProvider(responses=["ok"]))
    agent.run("what is my server IP?")
    first = store.get(1)
    assert first is not None and first.hits == 1

    def _boom(**kwargs: Any) -> Any:
        raise RuntimeError("provider exploded")

    agent.provider.chat = _boom  # type: ignore[method-assign]
    with pytest.raises(RuntimeError):
        agent.run("what is my server IP?")
    second = store.get(1)
    assert second is not None and second.hits == 2


def test_recall_marks_hits_once_and_flushes_via_tool_tracker(tmp_path: Path) -> None:
    """Two recalls of the same fact in one task increment hits once after flush."""
    store = MarkdownMemoryStore(tmp_path)
    store.add("Deploy rule uses blue green", tags=["deploy"])
    agent = build_agent(workspace_path=tmp_path, provider=FakeProvider(responses=[]))
    mem_tool = agent.executor.registry.get("memory")
    assert mem_tool is not None
    tracker = HitTracker(store)
    mem_tool.set_hit_tracker(tracker)
    tracker.begin_task()
    for idx in range(2):
        res = agent.executor.run(
            ToolCall(
                id=f"q{idx}",
                name="memory",
                arguments={"operation": "recall", "query": "deploy"},
            )
        )
        assert res.ok
    assert tracker.pending_ids == (1,)
    assert tracker.flush() == 1
    loaded = store.get(1)
    assert loaded is not None and loaded.hits == 1


def test_ranking_sign_recency_cap_and_hit_cap(tmp_path: Path) -> None:
    """bm25 sign flips to positive; hit and recency boosts are capped."""
    assert relevance_from_bm25(-2.5) == 2.5
    assert relevance_from_bm25(2.5) == 0.0
    assert rank_score(-1.0, hits=10, updated="2027-03-19T00:00:00", now=NOW) == 0.0
    fresh = rank_score(1.0, hits=0, updated="2027-03-19T12:00:00", now=NOW)
    assert fresh == pytest.approx(1.05)  # fixed recency cap of +5%
    old = rank_score(1.0, hits=0, updated="2026-01-01T00:00:00", now=NOW)
    assert old == pytest.approx(1.0)
    hit_boost = rank_score(1.0, hits=10, updated="2026-01-01T00:00:00", now=NOW)
    hit_boost_cap = rank_score(1.0, hits=99, updated="2026-01-01T00:00:00", now=NOW)
    assert hit_boost == pytest.approx(2.0)
    assert hit_boost_cap == pytest.approx(2.0)

    store = MarkdownMemoryStore(tmp_path)
    store.add("server deploy rule", tags=["server"])
    idx = MemoryIndex(store)
    hits = idx.search("server")
    assert hits and hits[0].score > 0.0


def test_floor_is_applied_before_rank_boost() -> None:
    """A high-hit fact below the relevance floor is excluded even if boosted past it."""

    class _FakeIndex:
        def search(self, query: str, limit: int = 5) -> list[MemorySearchResult]:
            return [
                MemorySearchResult(
                    id=1,
                    text="low relevance many hits",
                    tags=(),
                    score=1.0,
                    created="2026-01-01T00:00:00",
                    updated="2026-01-01T00:00:00",
                    hits=100,
                    last_used="",
                ),
                MemorySearchResult(
                    id=2,
                    text="high relevance no hits",
                    tags=(),
                    score=1.5,
                    created="2026-01-01T00:00:00",
                    updated="2026-01-01T00:00:00",
                    hits=0,
                    last_used="",
                ),
            ]

    result = inject_memories(
        _FakeIndex(),  # type: ignore[arg-type]
        "deploy",
        max_inject=2,
        floor=1.2,
        now=NOW,
    )
    assert result.fact_ids == (2,)


def test_rerank_results_uses_hit_and_recency_boost(tmp_path: Path) -> None:
    """Rerank lets hit counts and fresh updates reorder results."""
    results = [
        MemorySearchResult(
            id=1,
            text="a",
            tags=(),
            score=1.0,
            created="",
            updated="2027-03-19T00:00:00",
            hits=0,
            last_used="",
        ),
        MemorySearchResult(
            id=2,
            text="b",
            tags=(),
            score=1.0,
            created="",
            updated="2026-01-01T00:00:00",
            hits=10,
            last_used="",
        ),
    ]
    ranked = rerank_results(results, now=NOW)
    assert [r.id for r in ranked] == [2, 1]


def test_prune_candidates_stale_boundary_and_duplicate_ratio(tmp_path: Path) -> None:
    """Only >60-day stale facts and >=0.9 similar pairs are prune candidates."""
    store = MarkdownMemoryStore(tmp_path)
    _write_fact(store, 1, "Old fact never used", created="2027-01-01T00:00:00",
                updated="2027-01-01T00:00:00")
    _write_fact(store, 2, "Boundary fact", created="2027-01-18T12:00:00",
                updated="2027-01-18T12:00:00")  # exactly 60 days before NOW
    _write_fact(store, 3, "Use pytest -q to run the test suite", updated="2027-03-19T00:00:00")
    _write_fact(store, 4, "Use pytest -q to run the tests suite", updated="2027-03-19T00:00:00")
    _write_fact(store, 5, "Completely different durable fact", updated="2027-03-19T00:00:00")

    items = find_prune_items(store.list(), now=NOW)
    stale_ids = [item.ids for item in items if item.kind == "stale"]
    dup_pairs = [item.ids for item in items if item.kind == "duplicate"]
    assert stale_ids == [(1,)]
    assert dup_pairs == [(3, 4)]


def test_prune_changes_nothing_before_confirmation(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """/memory prune keeps everything when the user answers keep."""
    store = MarkdownMemoryStore(tmp_path)
    _write_fact(store, 1, "Old fact never used", updated="2026-01-01T00:00:00")
    _write_fact(store, 2, "Use pytest -q to run the test suite")
    _write_fact(store, 3, "Use pytest -q to run the tests suite")
    before = {p.name: p.read_bytes() for p in store.memory_dir.glob("0*.md")}

    scripted = iter(["/memory prune", "", "", "exit"])
    monkeypatch.setattr("builtins.input", lambda _: next(scripted))
    with patch("butter.cli.OllamaProvider", return_value=FakeProvider(responses=[])):
        assert main(["--workspace", str(tmp_path)]) == 0
    out = capsys.readouterr().out
    assert "Nothing changes until you confirm" in out
    after = {p.name: p.read_bytes() for p in store.memory_dir.glob("0*.md")}
    assert after == before


def test_prune_forget_uses_forget_path_and_merge_unions_tags_and_edits(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Prune forget audits id+length only; merge keeps one, unions tags, edits, forgets other."""
    store = MarkdownMemoryStore(tmp_path)
    _write_fact(store, 1, "Secret stale fact XYZ", updated="2026-01-01T00:00:00")
    _write_fact(
        store,
        2,
        "Use pytest -q to run the test suite",
        tags=("tests", "ci"),
        updated="2027-03-19T00:00:00",
    )
    _write_fact(
        store,
        3,
        "Use pytest -q to run the tests suite",
        tags=("tests", "pytest"),
        updated="2027-03-19T00:00:00",
    )

    scripted = iter(
        [
            "/memory prune",
            "forget",
            "merge",
            "y",
            "Use pytest -q to run the whole test suite",
            "exit",
        ]
    )
    monkeypatch.setattr("builtins.input", lambda _: next(scripted))
    with patch("butter.cli.OllamaProvider", return_value=FakeProvider(responses=[])):
        assert main(["--workspace", str(tmp_path)]) == 0
    out = capsys.readouterr().out
    assert "Forgot fact #1." in out
    assert "Note: earlier turns may still contain it" not in out
    assert "Merged into #2" in out
    assert "Forgot fact #3." in out

    assert store.get(1) is None
    assert store.get(3) is None
    merged = store.get(2)
    assert merged is not None
    assert merged.text == "Use pytest -q to run the whole test suite"
    assert merged.tags == ("tests", "ci", "pytest")

    log_dir = tmp_path / ".butter" / "log"
    log_text = "\n".join(
        p.read_text(encoding="utf-8") for p in log_dir.glob("*") if p.is_file()
    )
    assert "memory_forget" in log_text
    assert '"id": 1' in log_text
    assert f'"length": {len("Secret stale fact XYZ")}' in log_text
    assert "Secret stale fact XYZ" not in log_text
    assert "Use pytest -q to run the whole test suite" not in log_text


def test_save_rules_in_system_prompt_under_60_tokens(tmp_path: Path) -> None:
    """The save rules line asks for full sentences and costs <= 60 tokens."""
    agent = build_agent(workspace_path=tmp_path, provider=FakeProvider(responses=["ok"]))
    prompt = agent.build_system_prompt()
    assert "full sentences" in prompt
    assert "my editor is vim" in prompt
    line = next(
        ln
        for ln in prompt.splitlines()
        if ln.startswith("8. Memory: save durable facts only")
    )
    assert estimate_tokens(line) <= 60
    mem_tool = agent.executor.registry.get("memory")
    assert mem_tool is not None
    text_desc = mem_tool.parameters["properties"]["text"]["description"]
    assert "full self-contained sentence" in text_desc
    assert "my editor is vim" in text_desc


def test_soft_cap_200_vs_214_warns_only_and_never_blocks_save(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """200 facts has no warning; 214 warns in /memory and footer but saving still works."""
    assert soft_cap_warning(200, 200) == ""
    assert footer_warning(200, 200) == ""
    assert "214" in soft_cap_warning(214, 200)
    assert "prune?" in soft_cap_warning(214, 200)
    assert footer_warning(214, 200) == "memory: 214 facts (prune?)"

    store = MarkdownMemoryStore(tmp_path)
    for i in range(1, 215):
        _write_fact(store, i, f"Durable fact number {i}")
    assert len(store.list()) == 214
    # The soft cap never blocks saving.
    added = store.add("A new fact above the soft cap", source="user")
    assert added.id == 215
    assert len(store.list()) == 215

    agent = build_agent(workspace_path=tmp_path, provider=FakeProvider(responses=["ok"]))
    assert "memory: 215 facts (prune?)" in _agent_status_footer(agent)

    scripted = iter(["/memory", "exit"])
    monkeypatch.setattr("builtins.input", lambda _: next(scripted))
    with patch("butter.cli.OllamaProvider", return_value=FakeProvider(responses=[])):
        assert main(["--workspace", str(tmp_path)]) == 0
    out = capsys.readouterr().out
    assert "over the soft cap of 200 (prune?)" in out


def test_memory_soft_cap_config_loads(tmp_path: Path) -> None:
    """[memory] soft_cap config sets the soft cap."""
    cfg_dir = tmp_path / ".butter"
    cfg_dir.mkdir(parents=True, exist_ok=True)
    (cfg_dir / "config.toml").write_text("[memory]\nsoft_cap = 214\n", encoding="utf-8")
    loaded = load_config(workspace_root=tmp_path)
    assert loaded.config.memory_soft_cap == 214


def test_memory_tag_add_remove_and_validation(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """/memory tag adds/removes tags and rejects invalid tags."""
    store = MarkdownMemoryStore(tmp_path)
    store.add("Tagged durable fact", tags=["init"], source="user")
    long_tag = "x" * 30
    scripted = iter(
        [
            "/memory tag 1 add server host",
            "/memory tag 1 remove host",
            f"/memory tag 1 add {long_tag}",
            "/memory tag 1 add a b c d e",
            "/memory tag 1 bogus foo",
            "exit",
        ]
    )
    monkeypatch.setattr("builtins.input", lambda _: next(scripted))
    with patch("butter.cli.OllamaProvider", return_value=FakeProvider(responses=[])):
        assert main(["--workspace", str(tmp_path)]) == 0
    out = capsys.readouterr().out
    assert "Tags for fact #1: [init, server]" in out
    assert "limit is 24" in out
    assert "At most 5 tags" in out
    assert "Usage: /memory tag" in out
    loaded = store.get(1)
    assert loaded is not None
    assert loaded.tags == ("init", "server")


def test_hygiene_helper_edge_cases(tmp_path: Path) -> None:
    """Cover timestamp parsing, empty helpers, and missing-fact store paths."""
    from butter.memory.hygiene import (
        HitTracker as HT,
    )
    from butter.memory.hygiene import (
        parse_timestamp,
        recency_boost,
        utc_now,
    )
    from butter.memory.store import validate_tags

    assert parse_timestamp("") is None
    assert parse_timestamp("not-a-date") is None
    assert parse_timestamp("2027-03-19T12:00:00Z") == datetime(2027, 3, 19, 12, 0, 0)
    assert parse_timestamp("2027-03-19T14:00:00+02:00") == datetime(2027, 3, 19, 12, 0, 0)
    assert recency_boost("") == 0.0
    assert recency_boost("2027-01-01T00:00:00", now=NOW) == 0.0
    assert utc_now().tzinfo is None
    assert footer_warning(200, 200) == ""

    store = MarkdownMemoryStore(tmp_path)
    tracker = HT(store)
    tracker.begin_task()
    tracker.mark(999)
    assert tracker.flush() == 0  # missing fact: no write
    assert store.set_tags is not None
    with pytest.raises(Exception, match="not found"):
        store.set_tags(999, ["a"])
    assert store.record_hit(999) is None

    bad_fact = Fact(
        id=1,
        text="No timestamps fact",
        created="",
        updated="",
        source="user",
    )
    from butter.memory import find_prune_items as fpi

    assert fpi([bad_fact], now=NOW) == []
    assert validate_tags(["a", "A"]) == ("a",)


def test_remember_missing_text_names_text_argument_and_uses_no_slot(
    tmp_path: Path,
) -> None:
    """No text and no query gives the missing-text error, not the one-word error."""
    prompts: list[Any] = []

    def _prompt(ask: Any) -> str:
        prompts.append(ask)
        return "y"

    provider = FakeProvider(
        responses=[
            Message(
                role="assistant",
                content="",
                tool_calls=[
                    ToolCall(
                        id="m0",
                        name="memory",
                        arguments={"operation": "remember", "tags": ["note"]},
                    ),
                ],
            ),
            Message(
                role="assistant",
                content="",
                tool_calls=[
                    ToolCall(
                        id=f"r{i}",
                        name="memory",
                        arguments={
                            "operation": "remember",
                            "text": f"Durable fact number {i}",
                            "tags": ["note"],
                        },
                    )
                    for i in range(1, 4)
                ],
            ),
            "Done.",
        ]
    )
    agent = build_agent(
        workspace_path=tmp_path,
        provider=provider,
        mode="ask",
        prompt_fn=_prompt,
    )
    result = agent.run("save facts")
    tool_results = [m for m in result.messages if m.role == "tool"]
    first = tool_results[0].content
    assert MISSING_TEXT_ERROR in first
    assert "remember needs the `text` argument" in first
    assert "text='my editor is vim'" in first
    assert "not a single word" not in first  # not the one-word error
    assert len(prompts) == 3  # missing text used no save slot: 3 valid saves pass
    assert len(agent.memory_store.list()) == 3

    direct = agent.executor.run(
        ToolCall(id="d1", name="memory", arguments={"operation": "remember"})
    )
    assert not direct.ok
    assert MISSING_TEXT_ERROR in direct.output
    assert len(agent.memory_store.list()) == 3


def test_remember_query_fallback_saves_sentence_and_rejects_one_word(
    tmp_path: Path,
) -> None:
    """remember(query=...) saves a full sentence, rejects one word, and text wins."""
    provider = FakeProvider(
        responses=[
            Message(
                role="assistant",
                content="",
                tool_calls=[
                    ToolCall(
                        id="q1",
                        name="memory",
                        arguments={"operation": "remember", "query": "my editor is vim"},
                    ),
                    ToolCall(
                        id="q2",
                        name="memory",
                        arguments={"operation": "remember", "query": "editor"},
                    ),
                    ToolCall(
                        id="q3",
                        name="memory",
                        arguments={
                            "operation": "remember",
                            "text": "my shell is pwsh",
                            "query": "ignored query text",
                        },
                    ),
                ],
            ),
            "Done.",
        ]
    )
    agent = build_agent(
        workspace_path=tmp_path,
        provider=provider,
        mode="ask",
        prompt_fn=lambda _ask: "y",
    )
    result = agent.run("save facts")
    tool_results = [m for m in result.messages if m.role == "tool"]
    assert "Saved fact 1: my editor is vim" in tool_results[0].content
    assert ONE_WORD_ERROR in tool_results[1].content
    assert "Saved fact 2: my shell is pwsh" in tool_results[2].content
    saved = [f.text for f in agent.memory_store.list()]
    assert saved == ["my editor is vim", "my shell is pwsh"]

    direct = agent.executor.run(
        ToolCall(
            id="d1",
            name="memory",
            arguments={"operation": "remember", "query": "pwsh"},
        )
    )
    assert not direct.ok
    assert ONE_WORD_ERROR in direct.output
    assert len(agent.memory_store.list()) == 2

    mem_tool = agent.executor.registry.get("memory")
    assert mem_tool is not None
    query_desc = mem_tool.parameters["properties"]["query"]["description"]
    text_desc = mem_tool.parameters["properties"]["text"]["description"]
    assert "remember uses `text`" in query_desc
    assert "uses `text`, not `query`" in text_desc
    preview = mem_tool.preview({"operation": "remember", "query": "my editor is vim"})
    assert "my editor is vim" in preview


def test_prune_duplicate_forget_choices(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """forget <id> removes only that fact; bare forget keeps both; both removes both."""
    store = MarkdownMemoryStore(tmp_path)
    _write_fact(store, 1, "Use pytest -q to run the test suite")
    _write_fact(store, 2, "Use pytest -q to run the tests suite")

    scripted = iter(["/memory prune", "forget 2", "exit"])
    monkeypatch.setattr("builtins.input", lambda _: next(scripted))
    with patch("butter.cli.OllamaProvider", return_value=FakeProvider(responses=[])):
        assert main(["--workspace", str(tmp_path)]) == 0
    out = capsys.readouterr().out
    assert "Forgot fact #2." in out
    assert store.get(1) is not None
    assert store.get(2) is None

    other = tmp_path / "other"
    other.mkdir()
    store2 = MarkdownMemoryStore(other)
    _write_fact(store2, 1, "Use pytest -q to run the test suite")
    _write_fact(store2, 2, "Use pytest -q to run the tests suite")
    scripted = iter(["/memory prune", "forget", "exit"])
    monkeypatch.setattr("builtins.input", lambda _: next(scripted))
    with patch("butter.cli.OllamaProvider", return_value=FakeProvider(responses=[])):
        assert main(["--workspace", str(other)]) == 0
    out = capsys.readouterr().out
    assert "Give an id to forget: forget #1, forget #2, or forget both." in out
    assert "kept #1 and #2." in out
    assert store2.get(1) is not None and store2.get(2) is not None

    scripted = iter(["/memory prune", "forget both", "exit"])
    monkeypatch.setattr("builtins.input", lambda _: next(scripted))
    with patch("butter.cli.OllamaProvider", return_value=FakeProvider(responses=[])):
        assert main(["--workspace", str(other)]) == 0
    out = capsys.readouterr().out
    assert "Forgot fact #1." in out and "Forgot fact #2." in out
    assert store2.list() == []


def test_memory_soft_cap_below_one_is_rejected(tmp_path: Path) -> None:
    """[memory] soft_cap must be >= 1."""
    cfg_dir = tmp_path / ".butter"
    cfg_dir.mkdir(parents=True, exist_ok=True)
    for bad in (0, -5):
        (cfg_dir / "config.toml").write_text(
            f"[memory]\nsoft_cap = {bad}\n", encoding="utf-8"
        )
        with pytest.raises(ValueError, match="memory_soft_cap"):
            load_config(workspace_root=tmp_path)
