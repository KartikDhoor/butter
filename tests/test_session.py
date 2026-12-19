"""Unit tests for Butter session persistence and context discipline."""

from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any

import pytest

from butter.core import Message, ToolCall
from butter.session import (
    SessionCorruptionError,
    SessionNotFoundError,
    SessionStore,
    estimate_history_chars,
    estimate_message_chars,
)


@pytest.fixture
def store(tmp_path: Path) -> SessionStore:
    """Fixture providing a SessionStore rooted in a clean temporary directory."""
    return SessionStore(sessions_dir=tmp_path / "sessions")


def test_session_id_generation(store: SessionStore) -> None:
    """Session ID generation produces unique strings with chronological prefix."""
    id1 = store.create_session_id()
    id2 = store.create_session_id()

    assert id1 != id2
    assert len(id1) >= 15
    assert "_" in id1


def test_save_and_load_round_trip(store: SessionStore) -> None:
    """Messages survive disk round-trip with roles, content, tool calls, and meta."""
    messages = [
        Message(role="system", content="System instructions"),
        Message(role="user", content="List files in repo"),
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
            meta={"duration_ms": 12},
        ),
        Message(role="assistant", content="Found 2 files: file1.py and file2.py"),
    ]

    session_id = "test_round_trip_01"
    saved_path = store.save(session_id, messages)

    assert saved_path.exists()
    assert saved_path.name == f"{session_id}.jsonl"

    loaded = store.load(session_id)
    assert len(loaded) == len(messages)

    for orig, res in zip(messages, loaded):
        assert res.role == orig.role
        assert res.content == orig.content
        assert res.tool_calls == orig.tool_calls
        assert res.tool_call_id == orig.tool_call_id
        assert res.tool_name == orig.tool_name
        assert res.meta == orig.meta


def test_save_crash_safe_temp_rename(store: SessionStore) -> None:
    """Writing a session uses a temporary file and atomically replaces destination."""
    session_id = "test_crash_safe"
    store.save(session_id, [Message(role="user", content="Hello")])

    target = store.sessions_dir / f"{session_id}.jsonl"
    temp = store.sessions_dir / f"{session_id}.jsonl.tmp"

    assert target.exists()
    assert not temp.exists()


def test_load_nonexistent_session_raises_not_found(store: SessionStore) -> None:
    """Loading an unknown session ID raises SessionNotFoundError."""
    with pytest.raises(SessionNotFoundError, match="Session not found: unknown_id"):
        store.load("unknown_id")


def test_load_corrupted_json_raises_clean_error(store: SessionStore) -> None:
    """Corrupted JSON syntax raises SessionCorruptionError with filename details."""
    store._ensure_dir()
    corrupt_file = store.sessions_dir / "bad_json.json"
    corrupt_file.write_text("{\"messages\": [INVALID JSON}", encoding="utf-8")

    with pytest.raises(SessionCorruptionError, match="Corrupted session file 'bad_json.json'"):
        store.load("bad_json")


def test_load_invalid_structure_raises_corruption_error(store: SessionStore) -> None:
    """Non-dict / invalid schema data raises SessionCorruptionError."""
    store._ensure_dir()

    # Case 1: JSON root is a number
    (store.sessions_dir / "sess_num.json").write_text("12345", encoding="utf-8")
    with pytest.raises(SessionCorruptionError, match="expected dictionary"):
        store.load("sess_num")

    # Case 2: messages is not a list
    (store.sessions_dir / "sess_str.json").write_text(
        json.dumps({"messages": "not-a-list"}), encoding="utf-8"
    )
    with pytest.raises(SessionCorruptionError, match="'messages' field is not a list"):
        store.load("sess_str")

    # Case 3: message item is not a dict
    (store.sessions_dir / "sess_item.json").write_text(
        json.dumps({"messages": ["not-a-dict"]}), encoding="utf-8"
    )
    with pytest.raises(SessionCorruptionError, match="expected dict, got str"):
        store.load("sess_item")


def test_list_sessions_ordered_by_recency(store: SessionStore) -> None:
    """Sessions are listed in reverse chronological order (newest first)."""
    assert store.list_sessions() == []
    assert store.get_most_recent_session_id() is None

    store.save("session_1", [Message(role="user", content="first")])
    time.sleep(0.02)
    store.save("session_2", [Message(role="user", content="second")])
    time.sleep(0.02)
    store.save("session_3", [Message(role="user", content="third")])

    sessions = store.list_sessions()
    assert len(sessions) == 3
    assert [s.id for s in sessions] == ["session_3", "session_2", "session_1"]
    assert store.get_most_recent_session_id() == "session_3"


def test_prune_old_sessions(tmp_path: Path) -> None:
    """Session retention limits prune oldest sessions beyond threshold."""
    small_store = SessionStore(sessions_dir=tmp_path / "prune", max_retained_sessions=2)

    small_store.save("s1", [Message(role="user", content="1")])
    time.sleep(0.02)
    small_store.save("s2", [Message(role="user", content="2")])
    time.sleep(0.02)
    small_store.save("s3", [Message(role="user", content="3")])

    remaining = small_store.list_sessions()
    assert len(remaining) == 2
    assert [s.id for s in remaining] == ["s3", "s2"]
    assert not (small_store.sessions_dir / "s1.jsonl").exists()


def test_estimate_message_chars() -> None:
    """Character counter accounts for content, tool calls, and tool name."""
    msg1 = Message(role="user", content="12345")
    assert estimate_message_chars(msg1) == 5

    msg2 = Message(
        role="assistant",
        content="abc",
        tool_calls=[ToolCall(id="c", name="tool_a", arguments={"x": 1})],
    )
    # len("abc") + len("tool_a") + len('{"x": 1}')
    expected = 3 + len("tool_a") + len(json.dumps({"x": 1}))
    assert estimate_message_chars(msg2) == expected

    history = [msg1, msg2]
    assert estimate_history_chars(history) == 5 + expected


def test_truncate_history_within_budget(store: SessionStore) -> None:
    """Short history within budget is returned unmodified without truncation."""
    messages = [
        Message(role="system", content="sys"),
        Message(role="user", content="hello"),
        Message(role="assistant", content="hi"),
    ]

    truncated, was_truncated = store.truncate_history(messages, max_chars=1000)
    assert not was_truncated
    assert len(truncated) == 3
    assert truncated == messages


def test_truncate_history_exceeding_budget(store: SessionStore) -> None:
    """Excess history drops oldest turns, preserves system message, and adds notice."""
    messages = [
        Message(role="system", content="sys"),
        Message(role="user", content="old_turn_1: " + "a" * 200),
        Message(role="assistant", content="old_ans_1: " + "b" * 200),
        Message(role="user", content="recent_turn: " + "c" * 50),
        Message(role="assistant", content="recent_ans: " + "d" * 50),
    ]

    # Limit budget so old turn must be dropped
    truncated, was_truncated = store.truncate_history(messages, max_chars=300)

    assert was_truncated is True
    # Should contain: system prompt, truncation notice, recent user, recent assistant
    assert truncated[0].role == "system"
    assert truncated[0].content == "sys"
    assert truncated[1].role == "system"
    assert "truncated to fit context budget" in truncated[1].content
    assert any("recent_turn" in m.content for m in truncated)
    assert not any("old_turn_1" in m.content for m in truncated)


def test_truncate_history_cleans_orphaned_tool_messages(store: SessionStore) -> None:
    """Truncation drops orphaned tool results when their assistant call is dropped."""
    messages = [
        Message(role="system", content="sys"),
        Message(
            role="assistant",
            content="",
            tool_calls=[ToolCall(id="c1", name="read_file", arguments={"path": "a.txt"})],
        ),
        Message(role="tool", content="data" * 50, tool_call_id="c1", tool_name="read_file"),
        Message(role="user", content="final prompt"),
        Message(role="assistant", content="final answer"),
    ]

    truncated, was_truncated = store.truncate_history(messages, max_chars=180)
    assert was_truncated is True
    # Ensure no tool message remains orphaned without its assistant caller
    roles = [m.role for m in truncated]
    assert "tool" not in roles
    assert roles == ["system", "system", "user", "assistant"]


def test_load_with_budget_end_to_end(store: SessionStore) -> None:
    """load_with_budget loads from disk and enforces context budget."""
    messages = [
        Message(role="system", content="System instructions"),
        Message(role="user", content="Turn 1: " + "x" * 150),
        Message(role="assistant", content="Ans 1: " + "y" * 150),
        Message(role="user", content="Turn 2: keep me"),
    ]

    store.save("budget_sess", messages)
    loaded, was_truncated = store.load_with_budget("budget_sess", max_chars=200)

    assert was_truncated is True
    assert loaded[0].content == "System instructions"
    assert "truncated" in loaded[1].content
    assert loaded[-1].content == "Turn 2: keep me"


def test_session_store_workspace_initialization(tmp_path: Path) -> None:
    """SessionStore properly resolves .butter/sessions inside workspace root."""
    store1 = SessionStore(workspace=tmp_path)
    assert store1.sessions_dir == (tmp_path / ".butter" / "sessions").resolve()

    store2 = SessionStore()
    assert store2.sessions_dir == (Path.cwd() / ".butter" / "sessions").resolve()


def test_save_error_cleans_temp_and_raises(
    store: SessionStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    """When os.replace fails during save, temp file is cleaned up and SessionError is raised."""
    def failing_replace(_src: Any, _dst: Any) -> None:
        raise OSError("Disk write failed")

    monkeypatch.setattr("os.replace", failing_replace)

    from butter.session.jsonl import SessionWriteError

    with pytest.raises(SessionWriteError, match="Failed to save session"):
        store.save("fail_id", [Message(role="user", content="hello")])

    temp_files = list(store.sessions_dir.glob("*.tmp"))
    assert len(temp_files) == 0


def test_load_raw_list_format(store: SessionStore) -> None:
    """Session file containing a raw JSON list of message dicts is supported."""
    store._ensure_dir()
    raw_list = [
        {"role": "user", "content": "from raw list"},
        {"role": "assistant", "content": "ack"},
    ]
    path = store.sessions_dir / "raw_list.json"
    path.write_text(json.dumps(raw_list), encoding="utf-8")

    loaded = store.load("raw_list")
    assert len(loaded) == 2
    assert loaded[0].content == "from raw list"
    assert loaded[1].content == "ack"


def test_load_corrupted_message_dict_raises(store: SessionStore) -> None:
    """Corrupted message payload (e.g. invalid role type) raises SessionCorruptionError."""
    store._ensure_dir()
    payload = {
        "id": "corrupt_msg",
        "messages": [{"content": "missing role"}],
    }
    path = store.sessions_dir / "corrupt_msg.json"
    path.write_text(json.dumps(payload), encoding="utf-8")

    with pytest.raises(SessionCorruptionError, match="Corrupted message data at index 0"):
        store.load("corrupt_msg")


def test_truncate_history_without_system_prompt(store: SessionStore) -> None:
    """Truncation works when messages do not start with a system prompt."""
    messages = [
        Message(role="user", content="old " + "a" * 100),
        Message(role="assistant", content="old " + "b" * 100),
        Message(role="user", content="new keep"),
    ]

    truncated, was_truncated = store.truncate_history(messages, max_chars=120)
    assert was_truncated is True
    assert truncated[0].role == "system"
    assert "truncated" in truncated[0].content
    assert truncated[-1].content == "new keep"


def test_truncate_history_tight_budget(store: SessionStore) -> None:
    """Extreme low budget preserves truncation notice and handles empty remaining space."""
    messages = [
        Message(role="system", content="sys"),
        Message(role="user", content="hello world"),
    ]

    truncated, was_truncated = store.truncate_history(messages, max_chars=10)
    assert was_truncated is True
    assert truncated[0].role == "system"


def test_list_sessions_fallback_formats(store: SessionStore) -> None:
    """list_sessions parses raw lists and files without updated_at using file mtime."""
    store._ensure_dir()
    # File without updated_at
    (store.sessions_dir / "no_ts.json").write_text(
        json.dumps({"id": "no_ts", "messages": [{"role": "user", "content": "hi"}]}),
        encoding="utf-8",
    )
    # File with raw list
    (store.sessions_dir / "raw_arr.json").write_text(
        json.dumps([{"role": "user", "content": "hi"}]),
        encoding="utf-8",
    )

    sessions = store.list_sessions()
    ids = [s.id for s in sessions]
    assert "no_ts" in ids
    assert "raw_arr" in ids


def test_estimate_message_chars_unjsonable() -> None:
    """Estimator handles objects that cannot be json-dumped by converting to string."""
    class BadObj:
        def __str__(self) -> str:
            return "bad_str"

    msg = Message(
        role="assistant",
        content="",
        tool_calls=[ToolCall(id="1", name="call", arguments={"bad": BadObj()})],
    )
    assert estimate_message_chars(msg) > 0



def test_session_title_strips_control_chars_masks_and_truncates() -> None:
    """Titles drop control characters, mask keys, collapse spaces and cap at 60."""
    from butter.session.store import session_title

    masked = session_title("a\x00\x07 b api_key=sk-abcdef123456")
    assert "\x00" not in masked and "\x07" not in masked
    assert "sk-abcdef123456" not in masked
    assert masked.startswith("a b")

    long_title = session_title("x" * 120)
    assert len(long_title) == 60
    assert long_title.endswith("...")


def test_short_session_id_for_plain_ids() -> None:
    """Short ids keep the time part of a real id and cap other ids at 16 chars."""
    from butter.session.store import short_session_id

    assert short_session_id("20260101_101010_abcdef") == "101010_abcdef"
    assert short_session_id("plain-session-id") == "plain-session-id"


def test_same_workspace_comparison(tmp_path: Path) -> None:
    """Workspace comparison is path based and case-insensitive."""
    from butter.session.store import same_workspace

    assert same_workspace(str(tmp_path), tmp_path)
    assert same_workspace(str(tmp_path).upper(), tmp_path)
    assert not same_workspace(str(tmp_path / "other"), tmp_path)


def test_summarize_legacy_and_headerless_sessions(tmp_path: Path) -> None:
    """Summaries work for legacy JSON and for JSONL files without a header row."""
    store = SessionStore(workspace=tmp_path)
    store._ensure_dir()
    (store.sessions_dir / "legacy_one.json").write_text(
        json.dumps({"id": "legacy_one", "messages": [{"role": "user", "content": "old"}]}),
        encoding="utf-8",
    )
    (store.sessions_dir / "legacy_list.json").write_text(
        json.dumps([{"role": "user", "content": "listed"}]), encoding="utf-8"
    )
    (store.sessions_dir / "headerless.jsonl").write_text(
        json.dumps({"type": "user", "content": "no header"}) + "\n", encoding="utf-8"
    )

    summaries = {s.id: s for s in store.list_session_summaries(limit=10)}
    assert summaries["legacy_one"].title == "old"
    assert summaries["legacy_list"].title == "listed"
    assert summaries["headerless"].title == "no header"
    assert all(s.readable for s in summaries.values())


def test_summary_skips_undecodable_middle_lines(tmp_path: Path) -> None:
    """A bad line does not stop the title scan and is not counted."""
    store = SessionStore(workspace=tmp_path)
    store._ensure_dir()
    store.save("bad_mid", [Message(role="user", content="hello")])
    path = store.sessions_dir / "bad_mid.jsonl"
    path.write_bytes(path.read_bytes() + b"\xff\xfe garbage\n")
    summary = store.summarize_session(path)
    assert summary.title == "hello"
    assert summary.readable


def test_list_sessions_handles_unreadable_and_missing(tmp_path: Path) -> None:
    """list_sessions survives a broken file and an absent directory."""
    empty_store = SessionStore(sessions_dir=tmp_path / "absent")
    assert empty_store.list_sessions() == []
    assert empty_store.find_session_ids("x") == []

    store = SessionStore(workspace=tmp_path)
    store._ensure_dir()
    (store.sessions_dir / "broken.jsonl").write_bytes(b"\xff\xfe not json\n")
    (store.sessions_dir / "legacy.json").write_text(
        json.dumps({"messages": [{"role": "user", "content": "x"}]}), encoding="utf-8"
    )
    sessions = store.list_sessions()
    ids = {session.id for session in sessions}
    assert "broken" in ids
    assert "legacy" in ids
    assert store.find_session_ids("leg") == ["legacy"]


def test_session_workspace_and_retire_bak(tmp_path: Path) -> None:
    """session_workspace reads the header, and an existing .bak is replaced."""
    store = SessionStore(workspace=tmp_path)
    store.save("ws_sess", [Message(role="user", content="x")])
    assert store.session_workspace("ws_sess") == str(tmp_path.resolve())
    assert store.session_workspace("missing") == str(store.workspace)

    legacy = store.sessions_dir / "ws_sess.json"
    legacy.write_text(json.dumps({"messages": []}), encoding="utf-8")
    old_bak = store.sessions_dir / "ws_sess.json.bak"
    old_bak.write_text("stale", encoding="utf-8")
    store.retire_legacy_file("ws_sess")
    assert old_bak.read_text(encoding="utf-8") == json.dumps({"messages": []})
    assert not legacy.exists()


def test_listing_skips_tmp_and_bak_and_counts_odd_legacy(tmp_path: Path) -> None:
    """Listing ignores .tmp/.bak files, handles odd legacy roots and a missing dir."""
    store = SessionStore(workspace=tmp_path)
    store._ensure_dir()
    (store.sessions_dir / "one.json.tmp").write_text("{}", encoding="utf-8")
    (store.sessions_dir / "two.json.bak").write_text("{}", encoding="utf-8")
    (store.sessions_dir / "odd.json").write_text("123", encoding="utf-8")

    ids = {info.id for info in store.list_sessions()}
    assert ids == {"odd"}
    assert store.list_sessions()[0].message_count == 0
    assert list_session_summaries_missing(tmp_path) == []


def list_session_summaries_missing(tmp_path: Path) -> list[object]:
    """Return summaries for a store whose session directory does not exist."""
    return SessionStore(sessions_dir=tmp_path / "gone").list_session_summaries()


def test_summary_ignores_bad_and_blank_lines(tmp_path: Path) -> None:
    """Blank and undecodable lines are skipped when reading the title."""
    store = SessionStore(workspace=tmp_path)
    store._ensure_dir()
    header = store.open_writer("scan").header.to_record()
    path = store.sessions_dir / "scan.jsonl"
    body = (
        json.dumps(header).encode("utf-8")
        + b"\n"
        + b'\xff "user" garbage\n'
        + b"\n"
        + json.dumps({"type": "user", "content": "real title"}).encode("utf-8")
        + b"\n"
    )
    path.write_bytes(body)
    summary = store.summarize_session(path)
    assert summary.title == "real title"
    assert summary.message_count == 2  # every non-empty body line is counted


def test_truncate_drops_leading_tool_messages(store: SessionStore) -> None:
    """A tight budget never starts the kept history on an orphaned tool result."""
    messages = [
        Message(role="tool", content="orphan result", tool_call_id="c0", tool_name="read_file"),
        Message(role="user", content="new " + "u" * 80),
    ]
    truncated, was_truncated = store.truncate_history(messages, max_chars=90)
    assert was_truncated
    assert all(message.role != "tool" for message in truncated)
