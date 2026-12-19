"""Tests for Session 4.7: JSONL session persistence and the crash-safe loader."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

from butter.agent.budget import build_prompt_messages
from butter.cli import build_agent
from butter.core import Message, ToolCall, wrap_untrusted
from butter.permissions import PermissionEngine
from butter.permissions.engine import Grant
from butter.providers import FakeProvider
from butter.session import (
    INTERRUPTED_OUTPUT,
    SessionStore,
    read_session,
)
from butter.session.jsonl import (
    SCHEMA_VERSION,
    SessionHeader,
    SessionWriteError,
    message_to_record,
)

REPO_ROOT = Path(__file__).resolve().parents[1]


def sample_messages() -> list[Message]:
    """Return a small conversation with tools and metadata."""
    return [
        Message(role="system", content="System instructions"),
        Message(role="user", content="List files"),
        Message(
            role="assistant",
            content="",
            tool_calls=[ToolCall(id="c1", name="list_files", arguments={"path": "."})],
        ),
        Message(
            role="tool",
            content="file1.py\nfile2.py",
            tool_call_id="c1",
            tool_name="list_files",
            meta={"ok": True, "duration_ms": 12},
        ),
        Message(role="assistant", content="Two files."),
    ]


def write_lines(path: Path, records: list[bytes]) -> None:
    """Write raw JSONL bytes with LF terminators only."""
    path.write_bytes(b"".join(line + b"\n" for line in records))


def test_header_is_first_line(tmp_path: Path) -> None:
    """The first line carries schema, id, start time, workspace, provider and model."""
    store = SessionStore(workspace=tmp_path)
    writer = store.open_writer("s_header", provider="ollama", model="qwen2.5-coder:3b")
    writer.append_message(Message(role="user", content="hello"))

    path = store.sessions_dir / "s_header.jsonl"
    lines = path.read_bytes().split(b"\n")
    header = json.loads(lines[0])
    assert header["type"] == "header"
    assert header["schema"] == SCHEMA_VERSION
    assert header["session_id"] == "s_header"
    assert header["started_at"]
    assert header["workspace"] == str(tmp_path.resolve())
    assert header["provider"] == "ollama"
    assert header["model"] == "qwen2.5-coder:3b"
    assert lines[1]
    assert lines[2] == b""

    text = path.read_text(encoding="utf-8").lower()
    assert "api_key" not in text
    assert "authorization" not in text


def test_each_event_appends_and_fsyncs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Every appended record does one flush plus fsync and never rewrites the file."""
    store = SessionStore(workspace=tmp_path)
    writer = store.open_writer("s_append")
    path = store.sessions_dir / "s_append.jsonl"
    before = path.read_bytes()

    calls: list[int] = []
    monkeypatch.setattr(os, "fsync", lambda fd: calls.append(fd))
    messages = sample_messages()[1:4]
    for msg in messages:
        writer.append_message(msg)

    assert len(calls) == len(messages)
    after = path.read_bytes()
    assert after.startswith(before)
    assert len(after.split(b"\n")) - 1 == len(messages) + 1
    assert not list(store.sessions_dir.glob("*.tmp"))


def test_truncated_last_line_is_dropped(tmp_path: Path) -> None:
    """A cut last line is dropped with one notice and earlier records survive."""
    store = SessionStore(workspace=tmp_path)
    store._ensure_dir()
    path = store.sessions_dir / "s_trunc.jsonl"
    header = SessionHeader("s_trunc", "2026-01-01T00:00:00+00:00", str(tmp_path), "p", "m")
    record = message_to_record(Message(role="user", content="keep me"))
    raw = json.dumps(record, ensure_ascii=False).encode("utf-8")
    path.write_bytes(
        json.dumps(header.to_record(), ensure_ascii=False).encode("utf-8")
        + b"\n"
        + raw
        + b"\n"
        + raw[:12]
    )

    result = read_session(path)
    assert [m.content for m in result.messages] == ["keep me"]
    assert len(result.notices) == 1
    assert "incomplete last record" in result.notices[0]
    assert result.corrupt_path is None


def test_truncated_mid_utf8_is_dropped(tmp_path: Path) -> None:
    """A last line cut inside a multi-byte character is dropped, not decoded."""
    store = SessionStore(workspace=tmp_path)
    store._ensure_dir()
    path = store.sessions_dir / "s_utf8.jsonl"
    header = SessionHeader("s_utf8", "", str(tmp_path), "p", "m")
    record = message_to_record(Message(role="user", content="héllo"))
    raw = json.dumps(record, ensure_ascii=False).encode("utf-8")
    cut = raw.index("é".encode("utf-8")) + 1
    path.write_bytes(
        json.dumps(header.to_record(), ensure_ascii=False).encode("utf-8")
        + b"\n"
        + raw[:cut]
        + b"\n"
    )

    result = read_session(path)
    assert result.messages == []
    assert any("incomplete last record" in n for n in result.notices)
    assert result.corrupt_path is None


def test_bad_middle_line_stops_and_copies_corrupt(tmp_path: Path) -> None:
    """A bad middle line stops the load, keeps earlier records and copies the file."""
    store = SessionStore(workspace=tmp_path)
    store._ensure_dir()
    path = store.sessions_dir / "s_mid.jsonl"
    header = SessionHeader("s_mid", "", str(tmp_path), "p", "m")
    first = json.dumps(message_to_record(Message(role="user", content="one")), ensure_ascii=False)
    second = json.dumps(message_to_record(Message(role="user", content="two")), ensure_ascii=False)
    write_lines(
        path,
        [
            json.dumps(header.to_record(), ensure_ascii=False).encode("utf-8"),
            first.encode("utf-8"),
            b"this is not json",
            second.encode("utf-8"),
        ],
    )
    original = path.read_bytes()

    result = read_session(path)
    assert [m.content for m in result.messages] == ["one"]
    assert result.corrupt_path is not None
    assert result.corrupt_path.read_bytes() == original
    assert any("bad record on line 3" in n for n in result.notices)


def test_orphan_tool_call_gets_synthetic_result(tmp_path: Path) -> None:
    """An unfinished last tool call gets a synthetic result and is not executed."""
    store = SessionStore(workspace=tmp_path)
    store._ensure_dir()
    path = store.sessions_dir / "s_orphan.jsonl"
    header = SessionHeader("s_orphan", "", str(tmp_path), "p", "m")
    assistant = message_to_record(
        Message(role="user", content="do it")
    )
    call = message_to_record(
        Message(
            role="assistant",
            content="",
            tool_calls=[ToolCall(id="c9", name="run_command", arguments={"command": "rm x"})],
        )
    )
    write_lines(
        path,
        [
            json.dumps(header.to_record(), ensure_ascii=False).encode("utf-8"),
            json.dumps(assistant, ensure_ascii=False).encode("utf-8"),
            json.dumps(call, ensure_ascii=False).encode("utf-8"),
        ],
    )

    result = read_session(path)
    last = result.messages[-1]
    assert last.role == "tool"
    assert last.tool_call_id == "c9"
    assert last.tool_name == "run_command"
    assert last.content == INTERRUPTED_OUTPUT
    assert any("synthetic result" in n for n in result.notices)


def test_unicode_line_separators_inside_content_round_trip(tmp_path: Path) -> None:
    """U+2028 and U+0085 stay inside one record because the loader splits on LF."""
    store = SessionStore(workspace=tmp_path)
    content = "before\u2028middle\u0085after"
    store.save("s_unicode", [Message(role="user", content=content)])
    path = store.sessions_dir / "s_unicode.jsonl"

    assert path.read_bytes().count(b"\n") == 2
    loaded = store.load("s_unicode")
    assert loaded[0].content == content
    assert len(read_session(path).messages) == 1


def test_crlf_inside_content_round_trip_and_lf_line_endings(tmp_path: Path) -> None:
    """Content keeps CRLF, but the file uses LF only between records."""
    store = SessionStore(workspace=tmp_path)
    content = "line1\r\nline2"
    store.save("s_crlf", [Message(role="user", content=content)])
    path = store.sessions_dir / "s_crlf.jsonl"

    raw = path.read_bytes()
    assert b"\r\n" not in raw
    assert b"line1\\r\\nline2" in raw
    assert store.load("s_crlf")[0].content == content


def test_compaction_rewrite_is_atomic(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A failed replace leaves the old file untouched and no temp file behind."""
    store = SessionStore(workspace=tmp_path)
    writer = store.open_writer("s_compact")
    writer.rewrite(sample_messages())
    path = store.sessions_dir / "s_compact.jsonl"
    original = path.read_bytes()

    def failing_replace(_src: object, _dst: object) -> None:
        raise PermissionError("locked")

    monkeypatch.setattr(os, "replace", failing_replace)
    with pytest.raises(SessionWriteError, match="Failed to save session"):
        writer.rewrite([Message(role="user", content="smaller")])
    monkeypatch.undo()

    assert path.read_bytes() == original
    assert not list(store.sessions_dir.glob("*.tmp"))

    writer.rewrite([Message(role="user", content="smaller")])
    assert store.load("s_compact") == [Message(role="user", content="smaller")]


def test_round_trip_gives_the_same_prompt(tmp_path: Path) -> None:
    """Reloaded history rebuilds the same prompt, including demoted and wrapped results."""
    store = SessionStore(workspace=tmp_path)
    messages = sample_messages()
    messages.insert(
        4,
        Message(
            role="tool",
            content=wrap_untrusted("untrusted body", "https://example.com", "web content"),
            tool_call_id="c1",
            tool_name="fetch_url",
            meta={"ok": True},
        ),
    )
    for turn in range(4):
        messages.append(
            Message(
                role="assistant",
                content="",
                tool_calls=[ToolCall(id=f"t{turn}", name="read_file", arguments={"path": "a"})],
            )
        )
        messages.append(
            Message(
                role="tool",
                content="x" * 500,
                tool_call_id=f"t{turn}",
                tool_name="read_file",
                meta={"ok": True},
            )
        )
    messages.append(Message(role="assistant", content="done"))

    store.save("s_round", messages)
    loaded = store.load("s_round")

    assert loaded == messages
    assert build_prompt_messages(messages) == build_prompt_messages(loaded)
    assert any(m.meta.get("demoted") for m in build_prompt_messages(messages))


def test_legacy_json_loads_and_migrates_to_jsonl(tmp_path: Path) -> None:
    """A 1.7 JSON session loads read-only and is renamed .bak on the next save."""
    store = SessionStore(workspace=tmp_path)
    store._ensure_dir()
    legacy = store.sessions_dir / "old_sess.json"
    legacy.write_text(
        json.dumps(
            {
                "id": "old_sess",
                "updated_at": "2026-01-01T00:00:00+00:00",
                "messages": [{"role": "user", "content": "old turn"}],
            }
        ),
        encoding="utf-8",
    )
    legacy_bytes = legacy.read_bytes()

    result = store.load_session("old_sess")
    assert result.legacy is True
    assert [m.content for m in result.messages] == ["old turn"]
    assert any("legacy JSON" in n for n in result.notices)
    assert not (store.sessions_dir / "old_sess.jsonl").exists()

    store.save("old_sess", result.messages)
    backup = store.sessions_dir / "old_sess.json.bak"
    assert backup.read_bytes() == legacy_bytes
    assert not legacy.exists()
    assert store.load("old_sess")[0].content == "old turn"


def test_sessions_folder_is_gitignored(tmp_path: Path) -> None:
    """.butter/.gitignore covers the sessions folder automatically."""
    store = SessionStore(workspace=tmp_path)
    store.save("s_git", [Message(role="user", content="hi")])

    assert store.sessions_dir.parent == (tmp_path / ".butter")
    assert store.sessions_dir.parent.name == ".butter"
    assert (tmp_path / ".butter" / ".gitignore").read_text(encoding="utf-8").strip() == "*"


def test_trusted_mode_and_grants_are_not_restored(tmp_path: Path) -> None:
    """A session saved in trusted mode with a domain grant loads with neither."""
    provider = FakeProvider(responses=["done"])
    agent = build_agent(workspace_path=tmp_path, provider=provider, mode="trusted")
    engine = agent.executor.policy
    assert isinstance(engine, PermissionEngine)
    engine.domain_grants.add("example.com:443")
    engine.grants["read_file"] = Grant(tool_name="read_file")

    store = SessionStore(workspace=tmp_path)
    session_id = store.create_session_id()
    writer = store.open_writer(session_id, provider="fake", model="fake-model")
    agent.on_message = writer.append_message
    agent.run("say done", reset=True)
    writer.ensure(agent.messages)

    records = [
        json.loads(line)
        for line in (store.sessions_dir / f"{session_id}.jsonl")
        .read_text(encoding="utf-8")
        .splitlines()
    ]
    header = records[0]
    assert header["type"] == "header"
    assert set(header) == {
        "t",
        "type",
        "schema",
        "session_id",
        "started_at",
        "workspace",
        "provider",
        "model",
    }
    allowed = {"header", "user", "assistant", "tool", "system"}
    assert all(record["type"] in allowed for record in records)
    bodies = json.dumps(records[1:]).lower()
    assert "example.com" not in bodies
    assert "permission" not in bodies
    assert "always_allow" not in bodies

    fresh = build_agent(workspace_path=tmp_path, provider=FakeProvider(responses=["x"]), mode="ask")
    fresh_engine = fresh.executor.policy
    assert isinstance(fresh_engine, PermissionEngine)
    assert fresh_engine.mode == "ask"
    assert fresh_engine.domain_grants == set()
    assert fresh_engine.grants == {}
    assert store.load(session_id)


def test_hard_kill_keeps_the_session_file_loadable(tmp_path: Path) -> None:
    """A real process kill at 20 points always leaves a loadable session."""
    script = Path(__file__).parent / "fixtures" / "kill_child.py"
    assert script.exists()

    for index in range(20):
        workspace = tmp_path / f"kill_{index}"
        workspace.mkdir()
        sessions_dir = workspace / ".butter" / "sessions"
        process = subprocess.Popen(
            [sys.executable, str(script), str(workspace)],
            cwd=str(REPO_ROOT),
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        try:
            deadline = time.time() + 20
            while not list(sessions_dir.glob("*.jsonl")) and time.time() < deadline:
                time.sleep(0.01)
            time.sleep(0.03 + index * 0.1)
            process.kill()
        finally:
            process.wait(timeout=20)

        files = list(sessions_dir.glob("*.jsonl"))
        assert files, f"no session file on iteration {index}"
        result = read_session(files[0])
        assert result.header is not None
        assert result.header.session_id
        roles = {m.role for m in result.messages}
        assert roles <= {"system", "user", "assistant", "tool"}
        if result.messages and result.messages[-1].role == "assistant":
            assert not result.messages[-1].tool_calls or any(
                m.role == "tool" for m in result.messages[-3:]
            )
        for msg in result.messages:
            if msg.role == "tool":
                assert msg.tool_call_id


def test_empty_file_reports_notice(tmp_path: Path) -> None:
    """An empty session file loads as zero messages with a notice."""
    path = tmp_path / "empty.jsonl"
    path.write_bytes(b"")

    result = read_session(path)
    assert result.messages == []
    assert any("empty" in n for n in result.notices)
    assert result.header is None


def test_missing_header_is_reported(tmp_path: Path) -> None:
    """Records without a header line still load, with a notice."""
    path = tmp_path / "no_header.jsonl"
    record = message_to_record(Message(role="user", content="hi"))
    path.write_bytes(json.dumps(record, ensure_ascii=False).encode("utf-8") + b"\n")

    result = read_session(path)
    assert [m.content for m in result.messages] == ["hi"]
    assert any("No session header" in n for n in result.notices)


@pytest.mark.parametrize(
    "record",
    [
        {"type": "unknown", "content": "x"},
        {"type": "assistant", "content": "x", "tool_calls": "not-a-list"},
        {"type": "assistant", "content": "x", "tool_calls": [{"id": "c"}]},
        {"type": "user", "content": 5},
        {"type": "user", "content": "x", "meta": "bad"},
    ],
)
def test_invalid_record_shape_counts_as_bad_line(
    tmp_path: Path, record: dict[str, object]
) -> None:
    """Malformed records are treated as a bad line and never crash the loader."""
    path = tmp_path / "bad_shape.jsonl"
    header = SessionHeader("bad_shape", "", "", "p", "m")
    write_lines(
        path,
        [json.dumps(header.to_record()).encode("utf-8"), b"garbage", json.dumps(record).encode()],
    )
    result = read_session(path)
    assert result.messages == []
    assert result.corrupt_path is not None


def test_ensure_appends_new_messages_and_rewrites_after_compaction(tmp_path: Path) -> None:
    """ensure() only appends new events, and rewrites when history changes."""
    store = SessionStore(workspace=tmp_path)
    writer = store.open_writer("s_ensure")
    path = store.sessions_dir / "s_ensure.jsonl"

    first = Message(role="user", content="one")
    second = Message(role="assistant", content="two")
    writer.ensure([first])
    writer.ensure([first, second])
    lines = path.read_bytes().split(b"\n")
    assert len(lines) == 4  # header + 2 records + trailing empty

    writer.ensure([Message(role="user", content="compacted")])
    assert [m.content for m in store.load("s_ensure")] == ["compacted"]


def test_append_write_error_raises_session_write_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A write failure during append raises SessionWriteError."""
    import builtins

    store = SessionStore(workspace=tmp_path)
    writer = store.open_writer("s_fail")
    real_open = builtins.open

    def failing_open(file: object, mode: str = "r", *args: object, **kwargs: object) -> object:
        if "a" in mode and str(file).endswith(".jsonl"):
            raise OSError("disk full")
        return real_open(file, mode, *args, **kwargs)

    monkeypatch.setattr(builtins, "open", failing_open)
    with pytest.raises(SessionWriteError, match="Failed to write session"):
        writer.append_message(Message(role="user", content="x"))
