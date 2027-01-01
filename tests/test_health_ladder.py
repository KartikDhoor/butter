"""Tests for the read-only repair ladder, loop breaker, and ledger (Sessions 7.15-7.16)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from butter.agent import Agent, AgentConfig
from butter.core import Message, ToolCall, ToolResult
from butter.health.ladder import (
    LADDER_TABLE,
    MAX_ADDED_CHARS,
    LoopBreaker,
    RepairLadder,
    cap_ladder_text,
    estimate_tokens,
    last_output_lines,
    nearest_region,
)
from butter.health.ledger import FailureLedger
from butter.health.taxonomy import (
    ARGS_INVALID,
    DECISION_CLASSES,
    EDIT_NO_MATCH,
    EDIT_STALE,
    EDIT_SYNTAX,
    ERROR_CLASSES,
    FS_NOT_FOUND,
    FS_TOO_LARGE,
    PERM_DENIED,
    UNKNOWN,
    event_for,
)
from butter.permissions import PermissionPolicy, WorkspaceGuard
from butter.providers import FakeProvider
from butter.session.audit import AuditLogger
from butter.tools import ToolExecutor, create_default_registry


def _executor(tmp_path: Path, *, ladder: bool = True) -> tuple[ToolExecutor, FailureLedger]:
    guard = WorkspaceGuard(root=tmp_path)
    ledger = FailureLedger(tmp_path)
    audit = AuditLogger(tmp_path)
    repair = RepairLadder(guard=guard)
    executor = ToolExecutor(
        registry=create_default_registry(guard=guard),
        policy=PermissionPolicy(),
        guard=guard,
        audit_logger=audit,
        ladder=repair if ladder else None,
        ledger=ledger,
    )
    return executor, ledger


def test_every_error_class_has_tuple_of_steps() -> None:
    """No single-element ladder entry may be a bare LadderStep."""
    assert set(LADDER_TABLE) == set(ERROR_CLASSES)
    for error_class, steps in LADDER_TABLE.items():
        assert isinstance(steps, tuple), error_class
        assert all(step.kind in {"ENRICH", "AUTO_READ", "SUGGEST", "STOP"} for step in steps)


@pytest.mark.parametrize("error_class", sorted(ERROR_CLASSES))
def test_ladder_budget_and_decisions(error_class: str, tmp_path: Path) -> None:
    """Each failure adds at most 200 tokens; decisions get no recovery text."""
    ladder = RepairLadder(workspace_root=tmp_path)
    result = ToolResult(ok=False, output="boom")
    updated = ladder.apply(
        error_class,
        result,
        tool_name="edit_file",
        args={"path": "notes.txt", "old_text": "example"},
    )
    if error_class in DECISION_CLASSES:
        assert updated.ladder_step is None
        assert updated.output == "boom"
    else:
        assert estimate_tokens(updated.output[len("boom") :]) <= 200
        assert len(updated.output) <= len("boom") + MAX_ADDED_CHARS + len("\n\n[recovery]\n")


def test_ladder_helpers(tmp_path: Path) -> None:
    """Nearest-region, cap, and last-output helpers behave on edge inputs."""
    region = nearest_region("alpha\nbeta one\ngamma\n", "beta one")
    assert "2 | beta one" in region and "100%" in region
    assert nearest_region("", "x") == ""
    assert nearest_region("abc", "") == ""
    assert last_output_lines("a\n\nb\nc\n", limit=2) == "b\nc"
    assert cap_ladder_text("short text") == "short text"
    long_text = "\n".join(f"line {i}" for i in range(200))
    capped = cap_ladder_text(long_text)
    assert "[recovery details truncated]" in capped
    assert len(capped) <= MAX_ADDED_CHARS


def test_misspelled_path_suggests_close_match(tmp_path: Path) -> None:
    """`readme.mdd` returns the correct `readme.md` suggestion in the first error."""
    (tmp_path / "readme.md").write_text("Hello", encoding="utf-8")
    (tmp_path / "other.txt").write_text("Other", encoding="utf-8")
    executor, ledger = _executor(tmp_path)

    failed = executor.run("read_file", {"path": "readme.mdd"})
    assert failed.error_class == FS_NOT_FOUND
    assert "readme.md" in failed.output
    assert "Suggested next step" in failed.output
    assert ledger.counts_by_class() == {FS_NOT_FOUND: 1}

    assert ledger.top_classes()[0].count == 1
    assert ledger.decision_count() == 0


def test_nearest_paths_and_best_match_edges(tmp_path: Path) -> None:
    """Parent listing and suggestions degrade gracefully when nothing matches."""
    (tmp_path / "sub").mkdir()
    (tmp_path / "sub" / "main.py").write_text("x = 1\n", encoding="utf-8")
    ladder = RepairLadder(workspace_root=tmp_path)
    res = ladder.apply(
        FS_NOT_FOUND,
        ToolResult(ok=False, output="missing"),
        args={"path": "sub/absent.py"},
    )
    assert "main.py" in res.output
    res2 = ladder.apply(
        FS_NOT_FOUND,
        ToolResult(ok=False, output="missing"),
        args={"path": "sub/zzzzzzzz.py"},
    )
    assert "list_files on the parent folder" in res2.output
    res3 = ladder.apply(
        FS_NOT_FOUND, ToolResult(ok=False, output="missing"), args={"path": "../escape.py"}
    )
    assert "outside the workspace" in res3.output


def test_edit_no_match_nearest_region_then_write_file_suggestion(tmp_path: Path) -> None:
    """Whitespace-broken edit shows the nearest region, then suggests write_file."""
    target = tmp_path / "notes.txt"
    target.write_text("first line\nsecond line\nthird line\n", encoding="utf-8")
    ladder = RepairLadder(workspace_root=tmp_path)
    first = ladder.apply(
        EDIT_NO_MATCH,
        ToolResult(ok=False, output="old_text not found"),
        tool_name="edit_file",
        args={"path": "notes.txt", "old_text": "first line wrong"},
        attempt=1,
    )
    assert "nearest region" in first.output and "1 | first line" in first.output
    assert "re-issue edit_file" in first.output
    second = ladder.apply(
        EDIT_NO_MATCH,
        ToolResult(ok=False, output="old_text not found"),
        tool_name="edit_file",
        args={"path": "notes.txt", "old_text": "first line wrong"},
        attempt=2,
    )
    assert "write_file" in second.output


def test_scripted_edit_no_match_then_success(tmp_path: Path) -> None:
    """A fake-provider conversation replays an edit failure and applies the fix."""
    (tmp_path / "notes.txt").write_text("alpha\nbeta\ngamma\n", encoding="utf-8")
    guard = WorkspaceGuard(root=tmp_path)
    ledger = FailureLedger(tmp_path)
    repair = RepairLadder(guard=guard)
    from butter.permissions.engine import PermissionEngine
    from butter.tools import BackupStore, EditFileTool

    registry = create_default_registry(guard=guard)
    registry.register(EditFileTool(guard=guard, backup_store=BackupStore(tmp_path)))
    executor = ToolExecutor(
        registry=registry,
        policy=PermissionEngine(mode="trusted"),
        guard=guard,
        ladder=repair,
        ledger=ledger,
    )
    responses = [
        Message(
            role="assistant",
            content="",
            tool_calls=[
                ToolCall(
                    id="c1",
                    name="edit_file",
                    arguments={"path": "notes.txt", "old_text": "beta wrong", "new_text": "BETA"},
                )
            ],
        ),
        Message(
            role="assistant",
            content="",
            tool_calls=[
                ToolCall(
                    id="c2",
                    name="edit_file",
                    arguments={"path": "notes.txt", "old_text": "beta", "new_text": "BETA"},
                )
            ],
        ),
        Message(role="assistant", content="Fixed."),
    ]
    agent = Agent(
        provider=FakeProvider(responses=responses),
        executor=executor,
        config=AgentConfig(max_turns=6),
        workspace_root=tmp_path,
    )
    result = agent.run("fix beta")
    assert result.finish_reason == "done"
    assert "beta wrong" not in (tmp_path / "notes.txt").read_text(encoding="utf-8")
    assert "BETA" in (tmp_path / "notes.txt").read_text(encoding="utf-8")


def test_edit_stale_auto_reads_file(tmp_path: Path) -> None:
    """EDIT_STALE auto-reads the changed file read-only and suggests re-applying."""
    (tmp_path / "notes.txt").write_text("brand new text\n", encoding="utf-8")
    ladder = RepairLadder(workspace_root=tmp_path)
    res = ladder.apply(
        EDIT_STALE,
        ToolResult(ok=False, output="File changed on disk since last read"),
        tool_name="edit_file",
        args={"path": "notes.txt", "old_text": "old"},
    )
    assert res.ladder_step == "auto_read,re_apply"
    assert "Auto-read 'notes.txt'" in res.output
    assert "brand new text" in res.output


def test_syntax_last_output_and_schema_enrichments(tmp_path: Path) -> None:
    """ENRICH steps add line numbers, exit output, and single-tool schemas."""
    ladder = RepairLadder(workspace_root=tmp_path, schema_for=lambda _n: {"type": "object"})
    syntax = ladder.apply(
        EDIT_SYNTAX,
        ToolResult(ok=False, output="Syntax error in 'a.py' at line 7, column 3"),
        args={"path": "a.py"},
    )
    assert "line 7, column 3" in syntax.output
    cmd = ladder.apply(
        "CMD_TIMEOUT",
        ToolResult(ok=False, output="Exit code: -1\nlast line of output"),
        args={},
    )
    assert "Exit code: -1" in cmd.output and "last line of output" in cmd.output
    args_res = ladder.apply(
        ARGS_INVALID, ToolResult(ok=False, output="bad args"), tool_name="read_file"
    )
    assert "Schema for this tool:" in args_res.output
    assert "single_call" in (args_res.ladder_step or "")
    no_schema = RepairLadder(workspace_root=tmp_path).apply(
        ARGS_INVALID, ToolResult(ok=False, output="bad args"), tool_name="read_file"
    )
    assert "Send one call" in no_schema.output
    stopped = ladder.apply(
        "PROVIDER_OOM", ToolResult(ok=False, output="oom"), args={}
    )
    assert "Stop and ask the user" in stopped.output
    assert stopped.ladder_step == "oom_settings"


def test_ladder_never_calls_write_exec_or_network(tmp_path: Path) -> None:
    """Safety guard: running every ladder step never executes a tool call."""
    executor, _ledger = _executor(tmp_path)
    original = executor.execute_step

    def guarded(tool: Any, args: dict[str, Any], context: Any = None) -> ToolResult:
        if tool.risk.value in {"write", "execute", "network"}:
            pytest.fail(f"ladder invoked risky tool: {tool.name}")
        return original(tool, args, context)

    executor.execute_step = guarded  # type: ignore[method-assign]
    assert executor.ladder is not None
    for error_class in ERROR_CLASSES:
        executor.ladder.apply(
            error_class,
            ToolResult(ok=False, output="Exit code: 1\nfailure"),
            tool_name="edit_file",
            args={"path": "missing.txt", "old_text": "old"},
        )


def test_loop_breaker_stops_three_identical_failures(tmp_path: Path) -> None:
    """Three identical failures stop the task with class and attempted steps."""
    guard = WorkspaceGuard(root=tmp_path)
    ledger = FailureLedger(tmp_path)
    repair = RepairLadder(guard=guard)
    executor = ToolExecutor(
        registry=create_default_registry(guard=guard),
        policy=PermissionPolicy(),
        guard=guard,
        ladder=repair,
        ledger=ledger,
    )
    calls = [
        Message(
            role="assistant",
            content="",
            tool_calls=[ToolCall(id=f"c{i}", name="read_file", arguments={"path": "gone.txt"})],
        )
        for i in range(4)
    ]
    agent = Agent(
        provider=FakeProvider(responses=calls),
        executor=executor,
        config=AgentConfig(max_turns=6, max_failures=99),
        workspace_root=tmp_path,
    )
    result = agent.run("find gone")
    assert result.finish_reason == "stuck"
    assert FS_NOT_FOUND in result.text
    assert "Ladder steps tried" in result.text
    assert result.tool_calls_count == 3


def test_loop_breaker_reset_and_decisions() -> None:
    """LoopBreaker resets on key changes and ignores decision classes."""
    breaker = LoopBreaker(limit=3)
    assert breaker.observe("read_file", PERM_DENIED) is False
    assert breaker.observe("read_file", FS_NOT_FOUND, "a.md") is False
    assert breaker.observe("read_file", FS_NOT_FOUND, "a.md") is False
    assert breaker.count() == 2
    breaker.record_step("nearest_paths")
    breaker.record_step(None)
    assert breaker.attempted_steps() == "nearest_paths"
    assert breaker.error_class() == FS_NOT_FOUND
    assert breaker.observe("read_file", FS_NOT_FOUND, "a.md") is True
    assert "FS_NOT_FOUND" in breaker.reason()
    breaker.reset()
    assert breaker.count() == 0
    assert breaker.attempted_steps() == "none"
    assert breaker.observe("read_file", None) is False


def test_failure_row_marked_recovered_on_next_success(tmp_path: Path) -> None:
    """A failure row flips recovered=1 when the next same call succeeds."""
    executor, ledger = _executor(tmp_path)
    assert executor.run("read_file", {"path": "later.md"}).ok is False
    (tmp_path / "later.md").write_text("ready", encoding="utf-8")
    assert executor.run("read_file", {"path": "later.md"}).ok is True
    assert ledger._query("SELECT recovered FROM failures") == [(1,)]


def test_ledger_rebuild_equals_incremental_and_db_delete(tmp_path: Path) -> None:
    """Deleting index.db and rebuilding restores the exact failure counts."""
    logger = AuditLogger(tmp_path)
    ledger = FailureLedger(tmp_path)
    context = dict(session="s1", task_id="t1", turn=1, model="qwen", provider="ollama")
    for index in range(3):
        event = event_for(
            tool="read_file", error_class=FS_NOT_FOUND, path="a.md", attempt=index + 1,
            **context,
        )
        if index == 0:
            event = event_for(
                tool="run_command", error_class=PERM_DENIED, **context
            )
        ledger.record(event)
        logger.log_failure(event.to_record())
    before = ledger.counts_by_class()
    assert before == {FS_NOT_FOUND: 2}
    assert ledger.counts_by_tool() == {"read_file": 2}
    assert ledger.top_classes(days=7, limit=5)[0].action
    assert ledger.decision_count() == 1

    ledger.db_path.unlink()
    assert ledger.rebuild() == 3
    assert ledger.counts_by_class() == before
    assert ledger.decision_count() == 1


def test_ledger_handles_corrupt_db(tmp_path: Path) -> None:
    """A corrupt database never raises into a task."""
    ledger = FailureLedger(tmp_path)
    ledger.db_path.parent.mkdir(parents=True, exist_ok=True)
    ledger.db_path.write_bytes(b"not a sqlite database")
    assert ledger.record(event_for(tool="read_file", error_class=UNKNOWN)) is None
    assert ledger.last_error is not None
    assert ledger.rebuild() == 0
    assert ledger.counts_by_class() == {}
    assert ledger._query("SELECT 1") == []
    ledger.mark_recovered(999)


def test_ledger_read_events_skips_bad_bytes_and_json(tmp_path: Path) -> None:
    """Unreadable log files and broken JSON lines do not stop rebuilds."""
    log_dir = tmp_path / ".butter" / "log"
    log_dir.mkdir(parents=True)
    (log_dir / "broken.jsonl").write_bytes(b'{"type": "failure", "error_class": "X"}\nnot json\n')
    ledger = FailureLedger(tmp_path)
    events = ledger.read_events()
    assert len(events) == 1 and events[0].error_class == "X"
    assert ledger.rebuild() == 1
    assert ledger.counts_by_class() == {"X": 1}

    import sqlite3
    from contextlib import closing

    with closing(sqlite3.connect(str(ledger.db_path))) as conn:
        assert ledger.rebuild(conn=conn) == 1
    assert ledger.counts_by_class() == {"X": 1}


def test_ladder_edge_helpers_and_empty_sections(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Path resolution, stat/read errors, and capped enrichment degrade safely."""
    from butter.health.ladder import LadderStep

    ladder = RepairLadder(workspace_root=tmp_path)
    assert ladder._resolve("") is None
    assert ladder._resolve(42) is None
    assert ladder._resolve("../outside.txt") is None
    stop = ladder._run_step(
        LadderStep("STOP", "oom_settings"), "PROVIDER_OOM", "oom",
        tool_name="", args={}, attempt=1,
    )
    assert "Stop and ask the user" in stop
    assert ladder._run_step(
        LadderStep("OTHER", "unknown"), "UNKNOWN", "err",
        tool_name="", args={}, attempt=1,
    ) == ""
    original = ToolResult(ok=False, output="boom")
    saved = ladder._run_step
    ladder._run_step = lambda *_a, **_kw: ""  # type: ignore[method-assign]
    try:
        assert ladder.apply(FS_NOT_FOUND, original) is original
    finally:
        ladder._run_step = saved  # type: ignore[method-assign]

    target = tmp_path / "big.txt"
    target.write_text("\n".join(f"row {i}" for i in range(30)), encoding="utf-8")
    empty = tmp_path / "empty.txt"
    empty.write_text("", encoding="utf-8")
    assert "more lines" in ladder._auto_read({"path": "big.txt"})
    assert "empty or unreadable" in ladder._auto_read({"path": "empty.txt"})
    assert "does not exist" in ladder._nearest_paths({"path": "no-dir/missing.txt"})
    assert "30 lines" in ladder._auto_read({"path": "big.txt"})
    region = nearest_region(
        target.read_text(encoding="utf-8"), "row 1\nrow 2\nrow 3\nrow 4", max_lines=2
    )
    assert "more lines" in region
    assert "[recovery details truncated]" in cap_ladder_text(
        "\n".join(["abcd"] * 20), max_chars=50
    )

    real_stat = Path.stat
    real_read = Path.read_text
    real_iter = Path.iterdir
    def fail_stat(self: Path, *args: Any, **kwargs: Any) -> Any:
        if self.name == "big.txt" and not kwargs:
            raise OSError("stat")
        return real_stat(self, *args, **kwargs)

    def fail_read(self: Path, *args: Any, **kwargs: Any) -> Any:
        if self.name == "big.txt":
            raise OSError("read")
        return real_read(self, *args, **kwargs)

    def fail_iter(self: Path, *args: Any, **kwargs: Any) -> Any:
        if self.name == "blocked_dir":
            raise OSError("iterdir")
        return real_iter(self, *args, **kwargs)

    monkeypatch.setattr(Path, "stat", fail_stat)
    monkeypatch.setattr(Path, "read_text", fail_read)
    monkeypatch.setattr(Path, "iterdir", fail_iter)
    size_hint = ladder._enrich(
        "file_size", FS_TOO_LARGE, "big", args={"path": "big.txt"}, tool_name="read_file"
    )
    assert "Size: 0 bytes." in size_hint
    assert ladder._read_text(target) == ""
    assert ladder._line_count(target) is None
    blocked = tmp_path / "blocked_dir"
    blocked.mkdir()
    assert ladder._nearest_paths({"path": "blocked_dir/missing.txt"}) == ""
    assert ladder._best_match(blocked / "missing.txt") == ""


def test_ladder_internal_folder_hint_avoids_auto_read_and_re_apply(tmp_path: Path) -> None:
    ladder = RepairLadder(WorkspaceGuard(tmp_path))
    res1 = ladder.apply(
        "EDIT_STALE",
        ToolResult(
            ok=False,
            output=(
                "Refused to write '.butter/backups/a.py': "
                "'.git/' and '.butter/' are protected folders."
            ),
        ),
        tool_name="write_file",
        args={"path": ".butter/backups/a.py"},
    )
    assert res1.ladder_step == "internal_folder"
    assert (
        "Do not read or write inside .butter/ or .git/; they are Butter's internal folders."
        in res1.output
    )
    assert "re-apply" not in res1.output

    res2 = ladder.apply(
        FS_NOT_FOUND,
        ToolResult(
            ok=False,
            output="Refused to read '.butter/x.py': '.butter/' is an internal folder.",
        ),
        tool_name="read_file",
        args={"path": ".butter/x.py"},
    )
    assert res2.ladder_step == "internal_folder"
    assert "To undo a change use Butter's undo command, not the backup files." in res2.output
    assert "tell them it is internal and cannot be shown" in res2.output


def test_ladder_memory_missing_id_uses_schema_not_reindex(tmp_path: Path) -> None:
    from butter.health.taxonomy import classify_tool_failure

    err = "id (integer) is required for update."
    cls = classify_tool_failure(tool_name="memory", output=err)
    ladder = RepairLadder(
        WorkspaceGuard(tmp_path),
        schema_for=lambda _n: {"type": "object", "properties": {"operation": {"type": "string"}}},
    )
    res = ladder.apply(cls, ToolResult(ok=False, output=err), tool_name="memory", args={})
    assert "butter reindex" not in res.output.lower()
    assert "forget/update need id: integer" in res.output


def test_ladder_unterminated_string_literal_hint(tmp_path: Path) -> None:
    ladder = RepairLadder(WorkspaceGuard(tmp_path))
    res = ladder.apply(
        "EDIT_SYNTAX",
        ToolResult(
            ok=False,
            output="Syntax error in 'hello.py' at line 3, column 7: unterminated f-string literal",
        ),
        tool_name="write_file",
        args={"path": "hello.py"},
    )
    assert "A quote broke across two lines" in res.output
    assert "chr(10)" in res.output


def test_ladder_edit_file_missing_suggests_write_file_and_keeps_entries(tmp_path: Path) -> None:
    (tmp_path / "existing.py").write_text("x = 1\n", encoding="utf-8")
    ladder = RepairLadder(WorkspaceGuard(tmp_path))
    res = ladder.apply(
        FS_NOT_FOUND,
        ToolResult(ok=False, output="File not found: 'new_mod.py'"),
        tool_name="edit_file",
        args={"path": "new_mod.py"},
    )
    assert "Entries: existing.py" in res.output
    assert (
        "'new_mod.py' does not exist. Create it with write_file (pass the full content); "
        "do not use edit_file for new files."
    ) in res.output

