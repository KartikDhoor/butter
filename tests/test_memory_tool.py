"""Unit tests for MemoryTool, permissions, migration, and slash commands (Session 7.3)."""

from __future__ import annotations

from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest

from butter.cli import build_agent, main
from butter.core import Risk, ToolCall
from butter.memory import MarkdownMemoryStore
from butter.permissions import NeedsAsk, PermissionEngine
from butter.providers.fake import FakeProvider
from butter.tools import CommandDenylist, MemoryTool, ToolExecutor, migrate_legacy_memory


def test_memory_tool_remember_recall_update_forget_and_caps(tmp_path: Path) -> None:
    """MemoryTool supports remember/recall/update/forget and caps recall at 5 results."""
    store = MarkdownMemoryStore(tmp_path)
    tool = MemoryTool(store=store)
    executor = ToolExecutor(
        registry=build_agent(
            workspace_path=tmp_path, provider=FakeProvider(responses=[]), mode="ask"
        ).executor.registry,
        policy=PermissionEngine(mode="ask"),
        guard=build_agent(
            workspace_path=tmp_path, provider=FakeProvider(responses=[]), mode="ask"
        ).executor.guard,
        prompt_fn=lambda _a: "y",
    )
    # Replace memory tool in executor registry with our store-backed instance
    executor.registry._tools["memory"] = tool

    for i in range(1, 7):
        res = executor.run(
            ToolCall(
                id=f"r{i}",
                name="memory",
                arguments={
                    "operation": "remember",
                    "text": f"Server deploy rule {i} on port 800{i}",
                    "tags": ["server", "deploy"],
                },
            )
        )
        assert res.ok
        assert f"Saved fact {i}:" in res.output

    rec = executor.run(
        ToolCall(id="q1", name="memory", arguments={"operation": "recall", "query": "server"})
    )
    assert rec.ok
    assert "omitted" in rec.output
    lines = [ln for ln in rec.output.splitlines() if " | " in ln]
    assert len(lines) == 5

    upd = executor.run(
        ToolCall(
            id="u1",
            name="memory",
            arguments={
                "operation": "update",
                "id": 1,
                "text": "Server deploy rule 1 updated to port 9000",
            },
        )
    )
    assert upd.ok
    assert "Updated fact 1:" in upd.output
    loaded = store.get(1)
    assert loaded is not None and "port 9000" in loaded.text

    fgt = executor.run(
        ToolCall(id="d1", name="memory", arguments={"operation": "forget", "id": 1})
    )
    assert fgt.ok
    assert "Forgot fact 1" in fgt.output
    assert store.get(1) is None


def test_memory_tool_permissions_and_plan_mode(tmp_path: Path) -> None:
    """Recall is auto-allowed; writes always prompt with exact fact text and no [a]."""
    agent = build_agent(
        workspace_path=tmp_path, provider=FakeProvider(responses=[]), mode="trusted"
    )
    engine = agent.executor.policy
    assert isinstance(engine, PermissionEngine)
    engine.grants["memory"] = True  # must never bypass memory write prompts
    mem_tool = agent.executor.registry.get("memory")

    # Recall is auto-allowed in trusted, ask, plan, locked
    for mode in ("ask", "plan", "trusted", "locked"):
        engine.mode = mode  # type: ignore[assignment]
        dec = engine.decide(mem_tool, {"operation": "recall", "query": "pytest"})
        assert not isinstance(dec, NeedsAsk) and dec.allowed is True

    # Write operations always prompt (no 'a' option) even in trusted mode
    engine.mode = "trusted"
    for op, args in (
        ("remember", {"operation": "remember", "text": "Exact fact text here", "tags": ["ci"]}),
        ("update", {"operation": "update", "id": 1, "text": "Updated exact fact text"}),
        ("forget", {"operation": "forget", "id": 1}),
    ):
        dec = engine.decide(mem_tool, args)
        assert isinstance(dec, NeedsAsk), f"{op} must prompt"
        assert dec.risk == Risk.WRITE
        assert "a" not in dec.options
        assert dec.options == ("y", "n", "e", "x")
        if "text" in args:
            assert str(args["text"]) in dec.preview

    # Plan mode exposes only recall in schema and blocks writes in decide()
    plan_tools = agent.executor.registry.for_model(mode="plan")
    plan_mem = [t for t in plan_tools if t.name == "memory"]
    assert len(plan_mem) == 1
    schema_ops = plan_mem[0].to_openai_schema()["function"]["parameters"]["properties"][
        "operation"
    ]["enum"]
    assert schema_ops == ["recall"]

    engine.mode = "plan"
    plan_write = engine.decide(
        mem_tool, {"operation": "remember", "text": "Blocked in plan mode"}
    )
    assert not isinstance(plan_write, NeedsAsk) and plan_write.allowed is False


def test_memory_dir_and_index_db_hard_blocked_for_write_edit_and_shell(
    tmp_path: Path,
) -> None:
    """write_file, edit_file, and run_command are blocked from touching memory/ or index.db."""
    agent = build_agent(
        workspace_path=tmp_path, provider=FakeProvider(responses=[]), mode="trusted"
    )
    engine = agent.executor.policy
    assert isinstance(engine, PermissionEngine)
    write_tool = agent.executor.registry.get("write_file")
    edit_tool = agent.executor.registry.get("edit_file")

    for bad_path in (
        ".butter/memory/0001-fact.md",
        ".butter/memory/.next_id",
        ".butter/index.db",
    ):
        d1 = engine.decide(write_tool, {"path": bad_path, "content": "x"})
        assert not isinstance(d1, NeedsAsk) and d1.allowed is False
        d2 = engine.decide(
            edit_tool, {"path": bad_path, "old_text": "a", "new_text": "b"}
        )
        assert not isinstance(d2, NeedsAsk) and d2.allowed is False

    denylist = CommandDenylist()
    for cmd in (
        "echo hi > .butter/memory/0001-fact.md",
        "rm -f .butter/index.db",
        "Set-Content .butter\\memory\\0001-fact.md 'x'",
    ):
        assert denylist.check(cmd) is not None, f"Expected denylist match for {cmd}"


def test_legacy_memory_md_migration_is_idempotent_and_keeps_hand_edits(
    tmp_path: Path,
) -> None:
    """12-line MEMORY.md migrates to 12 fact files and keeps hand edits in .imported."""
    legacy = tmp_path / ".butter" / "MEMORY.md"
    legacy.parent.mkdir(parents=True, exist_ok=True)
    lines = ["# Project memory", "# Hand comment kept", ""]
    lines.extend(f"- Migrated durable fact number {i}" for i in range(1, 13))
    lines.append("# Trailing hand note")
    legacy.write_text("\n".join(lines) + "\n", encoding="utf-8")

    store = MarkdownMemoryStore(tmp_path)
    count, note = migrate_legacy_memory(store)
    assert count == 12
    assert note is not None and "Migrated 12 fact(s)" in note
    assert not legacy.exists()

    imported = tmp_path / ".butter" / "MEMORY.md.imported"
    assert imported.is_file()
    imported_text = imported.read_text(encoding="utf-8")
    assert "# Hand comment kept" in imported_text
    assert "# Trailing hand note" in imported_text

    facts = store.list()
    assert len(facts) == 12
    assert all(f.source == "migrated" for f in facts)

    # Idempotent second run
    count2, note2 = migrate_legacy_memory(store)
    assert count2 == 0
    assert note2 is None
    assert len(store.list()) == 12


def test_slash_memory_and_forget_commands(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """/remember, /memory, /memory show, /memory edit, and /forget work in CLI."""
    scripted = iter(
        [
            "/remember Production server is 10.0.0.7",
            "/memory",
            "/memory show 1",
            "/memory edit 1",
            "/forget 1",
            "/memory",
            "exit",
        ]
    )
    monkeypatch.setattr("builtins.input", lambda _: next(scripted))
    monkeypatch.delenv("EDITOR", raising=False)
    with patch("butter.cli.OllamaProvider", return_value=FakeProvider(responses=[])):
        assert main(["--workspace", str(tmp_path)]) == 0
    out = capsys.readouterr().out
    assert "Saved fact #1" in out
    assert "Fact #1" in out
    assert "Fact file:" in out
    assert "Forgot fact #1." in out
    assert "earlier turns may still contain it; use /new" in out
    assert "No facts yet" in out


def test_memory_preview_strips_ansi_shows_count_tags_source_and_untrusted_warning(
    tmp_path: Path,
) -> None:
    """Previews strip ANSI/control chars, show count/tags/source, and warn after untrusted."""
    from butter.core import ToolResult
    from butter.tools.base import Tool

    class _DummyUntrustedTool(Tool):
        name = "web_search"
        description = "dummy"
        description_short = "dummy"
        risk = Risk.READ
        untrusted = True
        parameters = {"type": "object", "properties": {}, "required": []}

        def execute(self, args: dict[str, Any], context: Any = None) -> ToolResult:
            return ToolResult(ok=True, output="fetched untrusted snippet")

    agent = build_agent(
        workspace_path=tmp_path, provider=FakeProvider(responses=[]), mode="ask"
    )
    mem_tool = agent.executor.registry.get("memory")
    agent.memory_store.add("Existing fact text", tags=["init"], source="user")

    # 1. ANSI/control stripping + char count + tags + source on remember/update/forget
    rem_preview = mem_tool.preview(
        {
            "operation": "remember",
            "text": "\x1b[31mRed\x1b[0m fact\x07",
            "tags": ["a", "\x1b[32mb\x1b[0m"],
        }
    )
    assert "\x1b" not in rem_preview and "\x07" not in rem_preview
    assert "Red fact" in rem_preview
    assert "(8 chars" in rem_preview
    assert "source=model" in rem_preview
    assert "tags=[a, b]" in rem_preview

    upd_preview = mem_tool.preview(
        {"operation": "update", "id": 1, "text": "\x1b[1mNew fact\x1b[0m"}
    )
    assert "\x1b" not in upd_preview
    assert "8 chars" in upd_preview
    assert "source=user" in upd_preview
    assert "tags=[init]" in upd_preview

    fgt_preview = mem_tool.preview({"operation": "forget", "id": 1})
    assert "(18 chars" in fgt_preview
    assert "source=user" in fgt_preview
    assert "tags=[init]" in fgt_preview

    # 2. Untrusted warning appears after untrusted tool runs in the same task
    agent.executor.registry._tools["web_search"] = _DummyUntrustedTool()
    agent.executor.run(ToolCall(id="u1", name="web_search", arguments={}))
    prompts: list[NeedsAsk] = []

    def _capture_prompt(ask: NeedsAsk) -> str:
        prompts.append(ask)
        return "n"

    agent.executor.prompt_fn = _capture_prompt
    agent.executor.run(
        ToolCall(
            id="m1",
            name="memory",
            arguments={"operation": "remember", "text": "Clean fact"},
        )
    )
    assert len(prompts) == 1
    assert "untrusted content was read earlier in this task" in prompts[0].preview

    agent.executor.reset_task_state()
    prompts.clear()
    agent.executor.run(
        ToolCall(
            id="m2",
            name="memory",
            arguments={"operation": "remember", "text": "Clean fact"},
        )
    )
    assert "untrusted content was read earlier in this task" not in prompts[0].preview


def test_memory_edit_reruns_300_char_secret_and_one_line_checks(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """/memory edit <id> re-validates 300-char, secret, and one-line rules after $EDITOR."""
    from butter.memory.store import format_fact_file

    store = MarkdownMemoryStore(tmp_path)
    fact = store.add("Original durable fact", tags=["ok"], source="user")
    assert fact.path is not None
    original_bytes = fact.path.read_bytes()

    bad_bodies = [
        "x" * 301,
        "api_key=sk-abcdef1234567890abcdef",
        "line one\nline two",
    ]
    for bad_body in bad_bodies:
        def _fake_editor(cmd: list[str], **_kw: Any) -> None:
            from butter.memory import Fact

            target = Path(cmd[1])
            bad_fact = Fact(
                id=fact.id,
                text=bad_body,
                created=fact.created,
                updated=fact.updated,
                source=fact.source,
                tags=fact.tags,
            )
            target.write_text(format_fact_file(bad_fact), encoding="utf-8")

        monkeypatch.setenv("EDITOR", "fake-editor")
        monkeypatch.setattr("subprocess.run", _fake_editor)
        scripted = iter(["/memory edit 1", "exit"])
        monkeypatch.setattr("builtins.input", lambda _: next(scripted))
        with patch("butter.cli.OllamaProvider", return_value=FakeProvider(responses=[])):
            assert main(["--workspace", str(tmp_path)]) == 0
        out = capsys.readouterr().out
        assert "Rejected edit (restored original)" in out
        assert fact.path.read_bytes() == original_bytes


def test_memory_tool_audit_logs_id_and_length_only_not_text(tmp_path: Path) -> None:
    """Audit log records id and length only for memory writes, never the fact text."""
    from butter.session.audit import AuditLogger

    secret_fact = "Unique sensitive fact text XYZ123"
    logger = AuditLogger(workspace_root=tmp_path, session_id="mem-audit")
    agent = build_agent(
        workspace_path=tmp_path,
        provider=FakeProvider(responses=[]),
        mode="ask",
        prompt_fn=lambda _a: "y",
        audit_logger=logger,
    )
    res = agent.executor.run(
        ToolCall(
            id="m_audit",
            name="memory",
            arguments={"operation": "remember", "text": secret_fact, "tags": ["t"]},
        )
    )
    assert res.ok
    log_text = logger.jsonl_path.read_text(encoding="utf-8") + logger.log_path.read_text(
        encoding="utf-8"
    )
    assert secret_fact not in log_text
    assert f'"length": {len(secret_fact)}' in log_text
    assert secret_fact not in str(agent.executor.audit_log[-1].arguments)
    assert secret_fact not in agent.executor.audit_log[-1].result.output


def test_memory_tool_error_paths_locked_mode_and_existing_imported(tmp_path: Path) -> None:
    """Cover locked-mode block, MemoryTool error branches, and existing .imported merge."""
    store = MarkdownMemoryStore(tmp_path)
    tool = MemoryTool(store=store)
    engine = PermissionEngine(mode="locked")
    locked_write = engine.decide(tool, {"operation": "remember", "text": "blocked"})
    assert not isinstance(locked_write, NeedsAsk) and locked_write.allowed is False

    assert tool.execute({"operation": "recall", "query": "   "}).ok is False
    assert "No matching facts" in tool.execute({"operation": "recall", "query": "missing"}).output
    assert tool.execute({"operation": "update", "id": "bad"}).ok is False
    assert tool.execute({"operation": "forget", "id": "bad"}).ok is False
    assert tool.execute({"operation": "forget", "id": 999}).ok is False
    assert tool.execute({"operation": "bogus"}).ok is False
    assert tool.execute({"operation": "remember", "text": "   "}).ok is False

    legacy = tmp_path / ".butter" / "MEMORY.md"
    imported = tmp_path / ".butter" / "MEMORY.md.imported"
    legacy.parent.mkdir(parents=True, exist_ok=True)
    imported.write_text("# Old imported\n", encoding="utf-8")
    legacy.write_text("- New migrated line\n- \n- " + ("z" * 301) + "\n", encoding="utf-8")
    migrated, note = migrate_legacy_memory(store)
    assert migrated == 1
    assert note is not None and "skipped 1 invalid" in note
    assert "New migrated line" in imported.read_text(encoding="utf-8")


def test_memory_recall_emits_read_risk_on_tool_requested_event(tmp_path: Path) -> None:
    """memory(operation='recall') emits Risk.READ on ToolRequested for UI tool panels."""
    from butter.core import Message
    from butter.ui.events import ToolRequested

    provider = FakeProvider(
        responses=[
            Message(
                role="assistant",
                content="",
                tool_calls=[
                    ToolCall(
                        id="c1",
                        name="memory",
                        arguments={"operation": "recall", "query": "server"},
                    )
                ],
            ),
            "Done.",
        ]
    )
    agent = build_agent(workspace_path=tmp_path, provider=provider, mode="ask")
    events: list[ToolRequested] = []
    agent.event_bus.subscribe(
        lambda e: events.append(e) if isinstance(e, ToolRequested) else None
    )
    agent.run("recall server")
    assert len(events) == 1
    assert events[0].risk == Risk.READ
