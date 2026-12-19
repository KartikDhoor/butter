"""Tests for Session 4.8: --resume, /sessions, /clear and retention."""

from __future__ import annotations

import json
import os
import time
from pathlib import Path
from unittest.mock import patch

import pytest

from butter.cli import (
    SessionSelectionError,
    build_agent,
    format_sessions_list,
    main,
    resolve_resume_id,
    run_interactive_chat,
)
from butter.core import Message, ToolCall
from butter.providers import FakeProvider
from butter.session import SessionStore


def run_chat(
    tmp_path: Path,
    inputs: list[str],
    responses: list[object],
    monkeypatch: pytest.MonkeyPatch,
    extra_args: list[str] | None = None,
) -> int:
    """Run the interactive CLI once with scripted input and fake responses."""
    scripted = iter(inputs)
    monkeypatch.setattr("builtins.input", lambda _: next(scripted))
    provider = FakeProvider(responses=responses)  # type: ignore[arg-type]
    args = ["--workspace", str(tmp_path), *(extra_args or [])]
    with patch("butter.cli.OllamaProvider", return_value=provider):
        return main(args)


def session_files(tmp_path: Path) -> list[Path]:
    """Return the JSONL session files of a workspace, newest first by mtime."""
    return sorted(
        (tmp_path / ".butter" / "sessions").glob("*.jsonl"),
        key=lambda path: path.stat().st_mtime,
        reverse=True,
    )


def first_session_id(tmp_path: Path) -> str:
    """Return the id of the newest session file."""
    return session_files(tmp_path)[0].stem


def test_resume_round_trip_appends_to_same_file(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """A resumed session keeps one file and only appends new records."""
    assert run_chat(tmp_path, ["first question", "exit"], ["first answer"], monkeypatch) == 0
    files = session_files(tmp_path)
    assert len(files) == 1
    before = files[0].read_bytes()
    capsys.readouterr()

    assert (
        run_chat(
            tmp_path,
            ["second question", "exit"],
            ["second answer"],
            monkeypatch,
            ["--resume"],
        )
        == 0
    )
    out = capsys.readouterr().out
    assert "Resumed session" in out
    assert "second answer" in out

    files = session_files(tmp_path)
    assert len(files) == 1
    after = files[0].read_bytes()
    assert after.startswith(before)
    records = [json.loads(line) for line in after.split(b"\n") if line.strip()]
    contents = [record.get("content") for record in records if record.get("type") == "user"]
    assert contents == ["first question", "second question"]


def test_resume_by_id_and_prefix(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """`--resume <id>` and a unique prefix select the same session."""
    run_chat(tmp_path, ["one", "exit"], ["a1"], monkeypatch)
    first = first_session_id(tmp_path)
    time.sleep(0.01)
    run_chat(tmp_path, ["two", "exit"], ["a2"], monkeypatch, ["--new"])
    second = first_session_id(tmp_path)
    assert first != second
    capsys.readouterr()

    assert run_chat(tmp_path, ["three", "exit"], ["a3"], monkeypatch, ["--resume", first]) == 0
    out = capsys.readouterr().out
    assert f"Resumed session {first}" in out

    assert (
        run_chat(tmp_path, ["four", "exit"], ["a4"], monkeypatch, ["--resume", second[:-1]]) == 0
    )
    out = capsys.readouterr().out
    assert f"Resumed session {second}" in out


def test_resume_ambiguous_prefix_lists_matches(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """An ambiguous prefix lists the matches and exits with an error."""
    run_chat(tmp_path, ["one", "exit"], ["a1"], monkeypatch)
    run_chat(tmp_path, ["two", "exit"], ["a2"], monkeypatch, ["--new"])
    capsys.readouterr()

    assert run_chat(tmp_path, ["exit"], [], monkeypatch, ["--resume", "2"]) == 2
    captured = capsys.readouterr()
    assert "Ambiguous session prefix '2'" in captured.err
    assert "Use a longer prefix" in captured.err


def test_resume_refuses_other_workspace(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """A session recorded for another workspace is refused with a message."""
    other = tmp_path / "other"
    other.mkdir()
    run_chat(other, ["hi", "exit"], ["hello"], monkeypatch)
    source = first_session_id(other)
    target_ws = tmp_path / "target"
    (target_ws / ".butter" / "sessions").mkdir(parents=True)
    for path in (other / ".butter" / "sessions").glob("*.jsonl"):
        (target_ws / ".butter" / "sessions" / path.name).write_bytes(path.read_bytes())
    capsys.readouterr()

    assert run_chat(target_ws, ["exit"], [], monkeypatch, ["--resume", source]) == 2
    captured = capsys.readouterr()
    assert "belongs to workspace" in captured.err
    assert str(other.resolve()) in captured.err


def test_resume_with_no_sessions(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """`--resume` with no sessions exits with a clear message."""
    assert run_chat(tmp_path, ["exit"], [], monkeypatch, ["--resume"]) == 2
    captured = capsys.readouterr()
    assert "No saved sessions for this workspace" in captured.err


def test_resume_with_new_is_an_error(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """`--resume` and `--new` together are refused."""
    assert run_chat(tmp_path, ["exit"], [], monkeypatch, ["--resume", "--new"]) == 2
    captured = capsys.readouterr()
    assert "--resume and --new cannot be used together" in captured.err


def test_resume_banner_content(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """The resume banner shows id, count, times, mode, grants and the file note."""
    run_chat(tmp_path, ["hi", "exit"], ["hello"], monkeypatch, ["--mode", "trusted"])
    session_id = first_session_id(tmp_path)
    capsys.readouterr()

    assert run_chat(tmp_path, ["again", "exit"], ["hi again"], monkeypatch, ["--resume"]) == 0
    out = capsys.readouterr().out
    assert f"Resumed session {session_id}" in out
    assert "messages)" in out
    assert "Started " in out and "last activity" in out
    assert "Mode: ask" in out
    assert "Domain grants: none" in out
    assert "files in the workspace may have changed" in out


def test_resume_reports_provider_model_difference(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """A different model on resume prints a note, not an error."""
    run_chat(
        tmp_path, ["hi", "exit"], ["hello"], monkeypatch, ["--model", "qwen2.5-coder:3b"]
    )
    capsys.readouterr()

    assert (
        run_chat(
            tmp_path,
            ["again", "exit"],
            ["hi"],
            monkeypatch,
            ["--resume", "--model", "qwen2.5-coder:7b"],
        )
        == 0
    )
    out = capsys.readouterr().out
    assert "the session header used" in out
    assert "qwen2.5-coder:3b" in out
    assert "this run uses" in out
    assert "qwen2.5-coder:7b" in out


def test_resume_mentions_interrupted_tool_repair(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """A repaired orphan tool call is mentioned in the banner."""
    store = SessionStore(workspace=tmp_path)
    session_id = store.create_session_id()
    store.save(
        session_id,
        [
            Message(role="user", content="run it"),
            Message(
                role="assistant",
                content="",
                tool_calls=[ToolCall(id="c1", name="run_command", arguments={"command": "x"})],
            ),
        ],
    )
    capsys.readouterr()

    assert run_chat(tmp_path, ["exit"], [], monkeypatch, ["--resume", session_id]) == 0
    out = capsys.readouterr().out
    assert "repaired 1 interrupted tool call(s)" in out


def test_resume_with_single_task(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """`--resume <id> <task>` runs one task against the loaded history."""
    run_chat(tmp_path, ["my name is Ada", "exit"], ["noted"], monkeypatch)
    session_id = first_session_id(tmp_path)
    capsys.readouterr()

    provider = FakeProvider(responses=["You said your name is Ada."])
    with patch("butter.cli.OllamaProvider", return_value=provider):
        code = main(
            ["--workspace", str(tmp_path), "--resume", session_id, "what is my name?"]
        )
    out = capsys.readouterr().out
    assert code == 0
    assert "Resumed session" in out
    assert "You said your name is Ada." in out
    loaded = SessionStore(workspace=tmp_path).load(session_id)
    assert any("what is my name?" == message.content for message in loaded)


def test_resume_oversize_history_compacts_on_load(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """A history over a small model window is compacted at load, not refused."""
    store = SessionStore(workspace=tmp_path)
    session_id = store.create_session_id()
    history: list[Message] = [Message(role="system", content="sys")]
    for turn in range(40):
        history.append(Message(role="user", content=f"question {turn} " + "u" * 300))
        history.append(Message(role="assistant", content=f"answer {turn} " + "a" * 300))
    store.save(session_id, history)

    agent = build_agent(
        model="qwen2.5-coder:1.5b",
        workspace_path=tmp_path,
        provider=FakeProvider(responses=["ok"]),
        prompt_fn=None,
    )
    agent.config.context_window_tokens = 1200

    code = run_interactive_chat(
        agent,
        session_store=store,
        resume=session_id,
        input_fn=lambda _: "exit",
    )
    out = capsys.readouterr().out
    assert code == 0
    assert "Compacted" in out
    assert len(store.load(session_id)) < len(history)


def test_sessions_list_format_and_marking(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """/sessions shows short id, times, count, a cleaned title and marks the current."""
    store = SessionStore(workspace=tmp_path)
    session_id = store.create_session_id()
    store.save(
        session_id,
        [Message(role="user", content="check\x00\x07 the config api_key=sk-abcdef123456")],
    )
    time.sleep(0.01)
    run_chat(tmp_path, ["hello", "exit"], ["hi"], monkeypatch, ["--new"])
    capsys.readouterr()

    assert run_chat(tmp_path, ["/sessions", "exit"], [], monkeypatch) == 0
    out = capsys.readouterr().out
    assert "[sessions] 2 session(s)" in out
    assert "started " in out and "last " in out and "msg" in out
    assert "\x00" not in out
    assert "sk-abcdef123456" not in out
    assert "api_key=***REDACTED***" in out
    current = first_session_id(tmp_path)
    current_row = next(
        line for line in out.splitlines() if line.startswith("  ") and current[9:] in line
    )
    assert current_row.strip().startswith("*")


def test_sessions_list_shows_unreadable_file(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """A corrupt session file shows as (unreadable) and never crashes the list."""
    store = SessionStore(workspace=tmp_path)
    store._ensure_dir()
    (store.sessions_dir / "broken.jsonl").write_bytes(b"\xff\xfe not json\n")
    run_chat(tmp_path, ["/sessions", "exit"], [], monkeypatch)
    out = capsys.readouterr().out
    assert "(unreadable)" in out


def test_sessions_list_caps_at_twenty() -> None:
    """/sessions lists at most 20 rows, newest first."""
    store_root = Path(tempfile_dir())
    store = SessionStore(workspace=store_root)
    store.max_retained_sessions = 1000
    for index in range(25):
        store.save(
            f"20260101_0000{index:02d}_abc",
            [Message(role="user", content=f"session {index}")],
        )
        os.utime(
            store.sessions_dir / f"20260101_0000{index:02d}_abc.jsonl",
            (time.time() + index, time.time() + index),
        )
    summaries = store.list_session_summaries(limit=20)
    assert len(summaries) == 20
    assert summaries[0].title == "session 24"

    text = format_sessions_list(summaries, summaries[0].id, store_root)
    rows = [line for line in text.splitlines() if line.startswith("  ")]
    assert len(rows) == 20


def tempfile_dir() -> str:
    """Return a fresh temporary directory path."""
    import tempfile

    return tempfile.mkdtemp(prefix="butter_sessions_")


def test_prune_keeps_current_and_resumed(tmp_path: Path) -> None:
    """Pruning never deletes the protected session, even past the retention limit."""
    store = SessionStore(workspace=tmp_path, max_retained_sessions=2)
    for index in range(3):
        writer = store.open_writer(f"s{index}")
        writer.rewrite([Message(role="user", content=str(index))])
        time.sleep(0.01)
    assert store.get_most_recent_session_id() == "s2"

    pruned = store.prune_old_sessions(protected={"s0"})
    remaining = {session.id for session in store.list_sessions()}
    assert "s0" not in pruned
    assert "s0" in remaining
    assert "s2" in remaining


def test_clear_then_undo_restores_earlier_edit(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """/undo still restores a backup made before /clear."""
    target = tmp_path / "note.txt"
    target.write_text("original\n", encoding="utf-8")

    write_call = Message(
        role="assistant",
        content="",
        tool_calls=[
            ToolCall(
                id="w1",
                name="write_file",
                arguments={"path": "note.txt", "content": "changed\n"},
            )
        ],
    )
    responses: list[object] = [write_call, "written", "cleared", "restored"]
    code = run_chat(
        tmp_path,
        ["change the note", "/clear", "/mode", "/undo", "y", "exit"],
        responses,
        monkeypatch,
        ["--mode", "trusted"],
    )
    out = capsys.readouterr().out
    assert code == 0
    assert "[session] Cleared. Started new session" in out
    assert "Current permission mode: trusted" in out
    assert "Target: note.txt" in out
    assert "[undo] Restored note.txt" in out
    assert target.read_text(encoding="utf-8") == "original\n"


def test_clear_leaves_old_session_resumable(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """/clear starts a new file and the old session can still be resumed."""
    run_chat(tmp_path, ["first", "/clear", "second", "exit"], ["a1", "a2"], monkeypatch)
    out = capsys.readouterr().out
    assert "Cleared. Started new session" in out
    files = session_files(tmp_path)
    assert len(files) == 2

    old_id = [path.stem for path in files if b"first" in path.read_bytes()][0]
    store = SessionStore(workspace=tmp_path)
    old_messages = store.load(old_id)
    assert any(message.content == "first" for message in old_messages)

    assert run_chat(tmp_path, ["third", "exit"], ["a3"], monkeypatch, ["--resume", old_id]) == 0
    out = capsys.readouterr().out
    assert f"Resumed session {old_id}" in out


def test_resolve_resume_id_rejects_unknown_prefix(tmp_path: Path) -> None:
    """An unknown prefix raises a clear selection error."""
    store = SessionStore(workspace=tmp_path)
    store.save("20260101_101010_aaa", [Message(role="user", content="hi")])
    with pytest.raises(SessionSelectionError, match="No session id starts with 'zzz'"):
        resolve_resume_id(store, "zzz")


def test_empty_start_leaves_no_session_file(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Starting and exiting with no messages leaves no session file to resume."""
    assert run_chat(tmp_path, ["exit"], [], monkeypatch) == 0
    assert session_files(tmp_path) == []
    capsys.readouterr()

    assert run_chat(tmp_path, ["hello", "exit"], ["hi"], monkeypatch) == 0
    out = capsys.readouterr().out
    assert "Resumed session" not in out
    assert "[session] Started new session" in out


def test_clear_then_exit_does_not_leave_empty_session(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """/clear followed by exit keeps the old session and the next run resumes it."""
    run_chat(tmp_path, ["first question", "exit"], ["first answer"], monkeypatch)
    first_id = first_session_id(tmp_path)
    capsys.readouterr()

    assert run_chat(tmp_path, ["/clear", "exit"], [], monkeypatch) == 0
    assert [path.stem for path in session_files(tmp_path)] == [first_id]
    capsys.readouterr()

    assert run_chat(tmp_path, ["second question", "exit"], ["second answer"], monkeypatch) == 0
    out = capsys.readouterr().out
    assert f"Resumed session {first_id}" in out
    assert "Started new session" not in out
