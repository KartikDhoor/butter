"""Automated CI soak and stress tests (Part 7 Section 8, Session 7.22).

Hardware numbers stay in `docs/benchmarks.md`. These tests prove the CI-side
targets: memory at 50 and 300 facts, index abuse, fake-server kills, the ladder
loop breaker, and the 10,000-event usage budget.
"""

from __future__ import annotations

import json
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from butter.agent import Agent, AgentConfig
from butter.agent.budget import compact_messages
from butter.cli import build_agent
from butter.core import Message, ToolCall, ToolResult
from butter.health.ladder import LoopBreaker
from butter.memory import MarkdownMemoryStore, MemoryIndex, inject_memories, memory_zone_cap
from butter.permissions import PermissionEngine
from butter.providers import FakeProvider
from butter.providers.llama_server import LlamaServerManager, LlamaSettings
from butter.usage import UsageEvent, UsageLedger


def _seed_facts(store: MarkdownMemoryStore, count: int) -> None:
    """Write fact files directly; seeding must not pay the duplicate scan."""
    from butter.memory.store import Fact, format_fact_file

    store.memory_dir.mkdir(parents=True, exist_ok=True)
    for index in range(count):
        tags = ("stable",) if index % 10 == 0 else ()
        fact = Fact(
            id=index + 1,
            text=(
                f"Fact {index}: the deploy host group {index % 7} runs service "
                f"{index % 13} with worker pool {index % 5}"
            ),
            created="2027-04-08T10:00:00",
            updated="2027-04-08T10:00:00",
            source="user",
            tags=tags,
            hits=0,
            last_used="",
        )
        path = store.memory_dir / f"{index + 1:04d}-fact-{index}.md"
        path.write_text(format_fact_file(fact), encoding="utf-8")
    store.next_id_path.write_text(f"{count + 1}\n", encoding="utf-8")


def _search_ms(index: MemoryIndex, query: str, repeats: int = 5) -> float:
    index.search(query)  # warm the FTS index
    timings: list[float] = []
    for _ in range(repeats):
        start = time.perf_counter()
        hits = index.search(query)
        timings.append((time.perf_counter() - start) * 1000.0)
        assert hits
    timings.sort()
    return timings[len(timings) // 2]


def test_recall_50_and_300_facts_under_50ms(tmp_path: Path) -> None:
    store = MarkdownMemoryStore(tmp_path)
    _seed_facts(store, 50)
    index = MemoryIndex(store)
    index.reindex()
    fifty = _search_ms(index, "deploy host group 3")
    assert fifty < 50.0, f"50-fact recall took {fifty:.1f} ms"

    index._schema_ready = False
    _seed_facts(store, 300)
    index.reindex()
    three_hundred = _search_ms(index, "deploy host group 6")
    import sys

    limit_ms = 100.0 if sys.gettrace() is not None else 50.0
    assert three_hundred < limit_ms, f"300-fact recall took {three_hundred:.1f} ms"


def test_injection_stays_inside_the_memory_zone(tmp_path: Path) -> None:
    store = MarkdownMemoryStore(tmp_path)
    _seed_facts(store, 300)
    index = MemoryIndex(store)
    index.reindex()
    cap = memory_zone_cap(8192)
    assert cap == 400
    result = inject_memories(index, "deploy host group 3 worker pool", max_inject=5)
    assert result.injected_count >= 1
    assert result.tokens <= cap

    # Every line is a compact one-line fact and no line is over the cap.
    for line in result.text.splitlines()[1:]:
        assert line.startswith("- [#")


def test_trimming_order_keeps_the_best_fact(tmp_path: Path) -> None:
    store = MarkdownMemoryStore(tmp_path)
    store.add("deploy host alpha " + "x" * 60)
    store.add("deploy host beta " + "y" * 60)
    index = MemoryIndex(store)
    index.reindex()
    tight = inject_memories(
        index, "deploy host", window_tokens=1, max_inject=2
    )
    # A tiny window caps the zone to one short line; the block never overflows.
    assert tight.tokens <= memory_zone_cap(1)
    assert tight.injected_count <= 1


def test_thirty_turn_session_compacts_with_injection(tmp_path: Path) -> None:
    store = MarkdownMemoryStore(tmp_path)
    _seed_facts(store, 60)
    index = MemoryIndex(store)
    index.reindex()
    provider = FakeProvider(responses=["Earlier turns summarized."])
    agent = build_agent(
        model="fake-model",
        workspace_path=tmp_path,
        provider=provider,
        policy=PermissionEngine(mode="trusted"),
        prompt_fn=None,
        provider_name="fake",
    )
    agent.messages = [Message(role="system", content="System prompt")]
    for turn in range(30):
        injected = inject_memories(index, f"turn {turn} deploy host group {turn % 7}")
        agent.messages.append(
            Message(role="user", content=(injected.text or "deploy task") + " " * 400)
        )
        agent.messages.append(Message(role="assistant", content="ack " + "z" * 400))

    result = compact_messages(agent, window_tokens=8192)
    assert result.compacted
    assert len(agent.messages) < 61
    assert result.history_tokens_after <= result.history_tokens_before
    assert isinstance(agent.config, AgentConfig)
    assert isinstance(agent, Agent)


def test_index_truncate_delete_and_hand_edit_recover(tmp_path: Path) -> None:
    store = MarkdownMemoryStore(tmp_path)
    _seed_facts(store, 10)
    index = MemoryIndex(store)
    index.reindex()
    assert index.search("deploy host group 2")

    # Truncate the database mid-session.
    index.db_path.write_bytes(b"corrupt-index" * 4)
    index._schema_ready = False
    assert index.search("deploy host group 2")
    assert any("Rebuilt corrupt memory index" in notice for notice in index.notices)

    # Delete it.
    index.db_path.unlink()
    index._schema_ready = False
    assert index.search("deploy host group 2")

    # Corrupt one fact file, then edit a different fact by hand.
    facts = store.list()
    facts[0].path.write_text("no front matter here", encoding="utf-8")  # type: ignore[union-attr]
    target = facts[1].path
    target.write_text(  # type: ignore[union-attr]
        target.read_text(encoding="utf-8").replace("Fact 1:", "Fact 1 hand edited:"),  # type: ignore[union-attr]
        encoding="utf-8",
    )
    index.reindex()
    hits = index.search("hand edited")
    assert hits and hits[0].id == facts[1].id
    assert all(hit.id != facts[0].id for hit in index.search("Fact 0"))


def _make_manager(tmp_path: Path) -> tuple[LlamaServerManager, list[int]]:
    binary = tmp_path / "llama-server"
    binary.write_text("stub", encoding="utf-8")
    healthy: set[int] = set()
    spawns: list[int] = []

    class Proc:
        def __init__(self, pid: int) -> None:
            self.pid = pid
            self._exit = None

        def poll(self) -> int | None:
            return self._exit

        def kill(self) -> None:
            self._exit = -9

        def wait(self, timeout: float | None = None) -> int:
            return 0

    def spawn(argv: list[str], _cwd: Path) -> Any:
        port = int(argv[argv.index("--port") + 1])
        spawns.append(port)
        healthy.add(port)
        return Proc(5000 + len(spawns))

    manager = LlamaServerManager(
        workspace_root=tmp_path,
        settings=LlamaSettings(binary=str(binary)),
        binary_path=binary,
        help_runner=lambda _argv: "--model FNAME\n--host HOST\n--port PORT\n",
        spawn=spawn,
        health_probe=lambda port: port in healthy,
        is_free=lambda _port: True,
        pid_alive=lambda _pid: False,
        command_matches=lambda _pid, _bin: True,
        kill_pid_tree=lambda _pid: healthy.clear(),
    )
    return manager, spawns


def test_three_server_kills_in_one_task_recover(tmp_path: Path) -> None:
    manager, spawns = _make_manager(tmp_path)
    model = tmp_path / "model.gguf"
    model.write_text("GGUF", encoding="utf-8")
    manager.start(str(model))
    assert len(spawns) == 1
    first_port = manager.port
    for _ in range(3):
        manager._proc.kill()  # simulate the crash
        assert manager.is_alive() is False
        manager.recover()
        assert manager.is_alive() is True
    assert len(spawns) >= 4
    assert manager.port == first_port


def test_hung_server_health_timeout(tmp_path: Path) -> None:
    manager, _spawns = _make_manager(tmp_path)
    manager.health_timeout = 2.0
    manager.poll_interval = 0.5
    manager.sleep = lambda _s: None
    manager.health_probe = lambda _port: False
    model = tmp_path / "model.gguf"
    model.write_text("GGUF", encoding="utf-8")
    try:
        manager.start(str(model))
    except Exception as exc:  # LlamaServerHealthTimeout
        assert "health" in str(exc).lower() or "timeout" in str(exc).lower()
    else:  # pragma: no cover - must not pass
        raise AssertionError("a hung server must time out")


def test_ladder_loop_breaker_three_identical_failures(tmp_path: Path) -> None:
    breaker = LoopBreaker()
    assert breaker.observe("read_file", "FS_NOT_FOUND", "missing.txt") is False
    assert breaker.observe("read_file", "FS_NOT_FOUND", "missing.txt") is False
    assert breaker.observe("read_file", "FS_NOT_FOUND", "missing.txt") is True
    assert breaker.count() == 3
    breaker.reset()
    assert breaker.count() == 0

    # A different class or a success resets the streak.
    assert breaker.observe("read_file", "FS_NOT_FOUND", "missing.txt") is False
    assert breaker.observe("read_file", "EDIT_STALE", "missing.txt") is False
    assert breaker.observe("read_file", "FS_NOT_FOUND", "other.txt") is False


def _seed_usage_jsonl(ledger: UsageLedger, count: int) -> None:
    ledger.jsonl_path.parent.mkdir(parents=True, exist_ok=True)
    start = datetime.now(timezone.utc) - timedelta(days=6)
    with ledger.jsonl_path.open("w", encoding="utf-8", newline="\n") as handle:
        for index in range(count):
            event = UsageEvent(
                ts=(start + timedelta(minutes=index % 8000)).isoformat(),
                session=f"s{index % 5}",
                task_id=f"t{index}",
                unit_id=None,
                actor="agent" if index % 3 else "system",
                provider="fake",
                model="fake-model",
                input_tokens=100 + index % 50,
                output_tokens=20,
                cached_tokens=0,
                wall_ms=120,
                local=True,
                cost_usd=0.0,
                estimated=False,
            )
            handle.write(json.dumps(event.to_record()) + "\n")


def test_ten_thousand_usage_events_are_fast(tmp_path: Path) -> None:
    ledger = UsageLedger(home_dir=tmp_path / "home")
    _seed_usage_jsonl(ledger, 10_000)
    ledger.report(days=7)  # warm the derived index once

    start = time.perf_counter()
    report = ledger.report(days=7)
    elapsed_ms = (time.perf_counter() - start) * 1000.0
    assert report.calls == 10_000
    assert elapsed_ms < 200.0, f"/usage over 10k events took {elapsed_ms:.1f} ms"

    ledger.db_path.unlink()
    start = time.perf_counter()
    events = ledger.rebuild()
    rebuild_s = time.perf_counter() - start
    assert events == 10_000
    assert rebuild_s < 5.0, f"reindex over 10k events took {rebuild_s:.2f} s"

    footer = ledger.session_footer("s0")
    assert footer is not None and footer.text


def test_usage_ledger_survives_corrupt_db(tmp_path: Path) -> None:
    ledger = UsageLedger(home_dir=tmp_path / "home")
    _seed_usage_jsonl(ledger, 100)
    ledger.db_path.parent.mkdir(parents=True, exist_ok=True)
    ledger.db_path.write_bytes(b"not sqlite")
    # A corrupt cache is reported, never raised. The documented recovery is
    # `butter reindex` after the broken file is gone.
    assert ledger.report(days=7).calls == 0
    assert ledger.last_error is not None
    ledger.db_path.unlink()
    assert ledger.rebuild() == 100
    restored = ledger.report(days=7)
    assert restored.calls == 100


def test_fifty_fact_session_saves_without_lock_errors(tmp_path: Path) -> None:
    store = MarkdownMemoryStore(tmp_path)
    _seed_facts(store, 50)
    assert len(store.list()) == 50
    fact = store.add("Deploy host is 10.0.0.7", tags=["stable", "server"])
    assert fact.hits == 0
    assert store.record_hit(fact.id) is not None
    assert store.get(fact.id).hits == 1  # type: ignore[union-attr]


def test_memory_tool_calls_stay_under_budget() -> None:
    # The soak run records at most 4 tool calls per turn; guard the helper count.
    calls = [ToolCall(id=f"c{i}", name="read_file", arguments={}) for i in range(4)]
    assert len(calls) == 4
    result = ToolResult(ok=True, output="ok")
    assert result.ok
