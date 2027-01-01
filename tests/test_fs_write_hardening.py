"""Hardening tests for write_file, edit_file, staleness, and guard (A1-A8, B, C)."""

from __future__ import annotations

from pathlib import Path

import pytest

from butter.permissions.guard import WorkspaceGuard
from butter.tools.backups import BackupStore
from butter.tools.fs_write import EditFileTool, WriteFileTool
from butter.tools.staleness import READ_STAMPS


@pytest.fixture(autouse=True)
def _reset_stamps() -> None:
    READ_STAMPS.reset()


def test_a1_syntax_error_aborts_before_backup_or_write(tmp_path: Path) -> None:
    guard = WorkspaceGuard(tmp_path)
    bstore = BackupStore(tmp_path)
    wf = WriteFileTool(guard, backup_store=bstore)
    ef = EditFileTool(guard, backup_store=bstore)

    # New file with syntax error: no file, no backup
    r1 = wf.execute({"path": "new_bad.py", "content": "def bad(:\n    pass\n"})
    assert not r1.ok
    assert "   1 | def bad(:" in r1.output
    assert not (tmp_path / "new_bad.py").exists()
    assert bstore._load_index() == []

    # Existing file with invalid edit: unchanged, no backup
    good = tmp_path / "good.py"
    good.write_text("x = 1\n", encoding="utf-8")
    r2 = ef.execute({"path": "good.py", "old_text": "x = 1", "new_text": "def bad(:\n"})
    assert not r2.ok
    assert "   1 | def bad(:" in r2.output
    assert good.read_text(encoding="utf-8") == "x = 1\n"
    assert bstore._load_index() == []


def test_a2_encoding_safety_and_bom_preservation(tmp_path: Path) -> None:
    guard = WorkspaceGuard(tmp_path)
    bstore = BackupStore(tmp_path)
    wf = WriteFileTool(guard, backup_store=bstore)
    ef = EditFileTool(guard, backup_store=bstore)

    # Non-UTF-8 bytes rejected by edit_file
    bad_utf8 = tmp_path / "latin1.txt"
    bad_utf8.write_bytes(b"caf\xe9\n")
    r1 = ef.execute({"path": "latin1.txt", "old_text": "caf", "new_text": "tea"})
    assert not r1.ok
    assert "file is not UTF-8 text; not edited" in r1.output
    assert bad_utf8.read_bytes() == b"caf\xe9\n"

    # UTF-16 BOM rejected by edit_file
    u16 = tmp_path / "u16.txt"
    u16.write_bytes(b"\xff\xfea\x00b\x00")
    r2 = ef.execute({"path": "u16.txt", "old_text": "a", "new_text": "c"})
    assert not r2.ok
    assert "file is not UTF-8 text; not edited" in r2.output

    # NUL bytes rejected by both edit_file and write_file
    binf = tmp_path / "bin.dat"
    binf.write_bytes(b"abc\x00def")
    r3 = ef.execute({"path": "bin.dat", "old_text": "abc", "new_text": "xyz"})
    assert not r3.ok
    assert "file is not UTF-8 text; not edited" in r3.output
    r4 = wf.execute({"path": "bin.dat", "content": "hello"})
    assert not r4.ok
    assert binf.read_bytes() == b"abc\x00def"

    # UTF-8 BOM preserved by both edit_file and write_file
    bom_py = tmp_path / "bom.py"
    bom_py.write_bytes(b"\xef\xbb\xbfx = 1\n")
    r5 = ef.execute({"path": "bom.py", "old_text": "x = 1", "new_text": "x = 2"})
    assert r5.ok
    assert bom_py.read_bytes() == b"\xef\xbb\xbfx = 2\n"
    r6 = wf.execute({"path": "bom.py", "content": "x = 3\n"})
    assert r6.ok
    assert bom_py.read_bytes() == b"\xef\xbb\xbfx = 3\n"


def test_a3_write_crlf_preserved_and_subsequent_edit_succeeds(tmp_path: Path) -> None:
    guard = WorkspaceGuard(tmp_path)
    wf = WriteFileTool(guard)
    ef = EditFileTool(guard)

    # New file stays LF as given
    lf_file = tmp_path / "lf.py"
    r_new = wf.execute({"path": "lf.py", "content": "a = 1\nb = 2\n"})
    assert r_new.ok
    assert lf_file.read_bytes() == b"a = 1\nb = 2\n"

    # Existing CRLF file overwritten with LF content -> converted to CRLF, and subsequent edit works
    crlf_file = tmp_path / "win.py"
    crlf_file.write_bytes(b"a = 1\r\nb = 2\r\n")
    r_ow = wf.execute({"path": "win.py", "content": "a = 10\nb = 20\n"})
    assert r_ow.ok
    assert crlf_file.read_bytes() == b"a = 10\r\nb = 20\r\n"

    r_ed = ef.execute({"path": "win.py", "old_text": "b = 20", "new_text": "b = 30"})
    assert r_ed.ok
    assert crlf_file.read_bytes() == b"a = 10\r\nb = 30\r\n"


def test_a4_noop_writes_skip_backup_write_and_changed_files(tmp_path: Path) -> None:
    guard = WorkspaceGuard(tmp_path)
    bstore = BackupStore(tmp_path)
    wf = WriteFileTool(guard, backup_store=bstore)
    ef = EditFileTool(guard, backup_store=bstore)

    target = tmp_path / "same.py"
    target.write_text("x = 1\n", encoding="utf-8")
    mtime_before = target.stat().st_mtime_ns

    r_wf = wf.execute({"path": "same.py", "content": "x = 1\n"})
    assert r_wf.ok
    assert r_wf.output.startswith("No changes: file already has this content")
    assert "Do not write it again; go to the next step." in r_wf.output
    assert r_wf.changed_files == []
    assert target.stat().st_mtime_ns == mtime_before
    assert bstore._load_index() == []

    r_ef = ef.execute({"path": "same.py", "old_text": "x = 1", "new_text": "x = 1"})
    assert r_ef.ok
    assert r_ef.output.startswith("No changes: file already has this content")
    assert "Do not write it again; go to the next step." in r_ef.output
    assert r_ef.changed_files == []
    assert target.stat().st_mtime_ns == mtime_before
    assert bstore._load_index() == []


def test_a5_os_errors_and_reserved_names_cleanup_backup_and_stamp(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import errno

    guard = WorkspaceGuard(tmp_path)
    bstore = BackupStore(tmp_path)
    wf = WriteFileTool(guard, backup_store=bstore)
    ef = EditFileTool(guard, backup_store=bstore)

    # Reserved Windows names
    for name in ("CON", "nul.txt", "AUX"):
        r_res = wf.execute({"path": name, "content": "hi"})
        assert not r_res.ok
        assert "invalid file name" in r_res.output
        assert bstore._load_index() == []

    # Simulated OSError variants on write
    target = tmp_path / "f.py"
    target.write_text("x = 1\n", encoding="utf-8")
    READ_STAMPS.record(target)

    for err_obj, expected in [
        (PermissionError(errno.EACCES, "denied"), "permission denied"),
        (OSError(errno.ENOSPC, "no space"), "disk is full"),
        (OSError(errno.ENAMETOOLONG, "too long"), "path is too long"),
        (OSError(errno.EINVAL, "invalid"), "invalid file name"),
    ]:
        def _boom(_t: Path, _c: str, _e: OSError = err_obj) -> None:
            raise _e

        monkeypatch.setattr("butter.tools.fs_write._atomic_write_text", _boom)
        res = ef.execute({"path": "f.py", "old_text": "x = 1", "new_text": "x = 2"})
        assert not res.ok
        assert expected in res.output
        assert target.read_text(encoding="utf-8") == "x = 1\n"
        assert len(bstore._load_index()) >= 1
        assert READ_STAMPS.get(target) is None
        READ_STAMPS.record(target)


def test_a6_truncated_output_blocks_write_and_edit(tmp_path: Path) -> None:
    from butter.agent.loop import Agent, AgentConfig
    from butter.core import Message, ToolCall
    from butter.permissions import PermissionEngine
    from butter.providers.base import ChatResponse
    from butter.tools.executor import ToolExecutor
    from butter.tools.registry import ToolRegistry

    class _TruncatedProvider:
        name = "ollama"
        model = "fake"

        def __init__(self) -> None:
            self.calls = 0

        def chat(
            self,
            messages: list[Message],
            tools: list | None = None,
            **_kw: object,
        ) -> ChatResponse:
            self.calls += 1
            if self.calls == 1:
                return ChatResponse(
                    message=Message(
                        role="assistant",
                        content="",
                        tool_calls=[
                            ToolCall(
                                id="t1",
                                name="write_file",
                                arguments={"path": "cut.py", "content": "x = 1\n"},
                            )
                        ],
                    ),
                    finish_reason="length",
                )
            return ChatResponse(
                message=Message(role="assistant", content="Understood."),
                finish_reason="stop",
            )

    guard = WorkspaceGuard(tmp_path)
    reg = ToolRegistry()
    reg.register(WriteFileTool(guard))
    exe = ToolExecutor(registry=reg, policy=PermissionEngine(mode="trusted"), guard=guard)
    agent = Agent(provider=_TruncatedProvider(), executor=exe, config=AgentConfig(max_turns=3))  # type: ignore[arg-type]
    agent.run("Write cut.py")
    assert not (tmp_path / "cut.py").exists()
    tool_msgs = [m for m in agent.messages if m.role == "tool"]
    assert any("Your output was cut off." in m.content for m in tool_msgs)


def test_a7_protected_git_and_butter_folders_blocked(tmp_path: Path) -> None:
    guard = WorkspaceGuard(tmp_path)
    bstore = BackupStore(tmp_path)
    wf = WriteFileTool(guard, backup_store=bstore)
    ef = EditFileTool(guard, backup_store=bstore)

    (tmp_path / ".git").mkdir()
    (tmp_path / ".git" / "HEAD").write_text("ref: refs/heads/main\n", encoding="utf-8")
    (tmp_path / ".butter").mkdir(exist_ok=True)
    (tmp_path / ".butter" / "notes.md").write_text("hi\n", encoding="utf-8")

    for path in (".git/hooks/pre-commit", ".butter/notes.md"):
        rw = wf.execute({"path": path, "content": "bad"})
        assert not rw.ok
        assert "protected" in rw.output

    re_git = ef.execute({"path": ".git/HEAD", "old_text": "main", "new_text": "evil"})
    assert not re_git.ok
    assert "protected" in re_git.output
    re_b = ef.execute({"path": ".butter/notes.md", "old_text": "hi", "new_text": "evil"})
    assert not re_b.ok
    assert "protected" in re_b.output


def test_a8_duplicate_append_refused_and_unique_append_allowed(tmp_path: Path) -> None:
    guard = WorkspaceGuard(tmp_path)
    ef = EditFileTool(guard)
    target = tmp_path / "mod.py"
    target.write_text("def a():\n    return 1\n\ndef b():\n    return 2\n", encoding="utf-8")

    # Whole text already present
    r1 = ef.execute({"path": "mod.py", "old_text": "", "new_text": "def a():\n    return 1"})
    assert not r1.ok
    assert "This text is already in the file;" in r1.output

    # First 3 non-blank lines already present
    r2 = ef.execute({
        "path": "mod.py",
        "old_text": "",
        "new_text": "def a():\n    return 1\n\ndef b():\n    return 99",
    })
    assert not r2.ok
    assert "This text is already in the file;" in r2.output

    # New unique function appends normally
    r3 = ef.execute({"path": "mod.py", "old_text": "", "new_text": "def c():\n    return 3\n"})
    assert r3.ok
    assert "def c():" in target.read_text(encoding="utf-8")


def test_b2_staleness_normcase_key_matches_case_variants(tmp_path: Path) -> None:
    import os

    f_lower = tmp_path / "case_test.py"
    f_lower.write_text("x = 1\n", encoding="utf-8")
    f_upper = tmp_path / "CASE_TEST.PY"
    if os.name == "nt":
        assert READ_STAMPS.key(f_lower) == READ_STAMPS.key(f_upper)
        READ_STAMPS.record(f_lower)
        assert READ_STAMPS.get(f_upper) is not None


def test_c2_discard_backup_restores_original_and_deletes_new(tmp_path: Path) -> None:
    bstore = BackupStore(tmp_path)
    existing = tmp_path / "exist.txt"
    existing.write_text("orig\n", encoding="utf-8")
    e1 = bstore.create_backup(existing, tool_name="write_file")
    existing.write_text("changed\n", encoding="utf-8")
    bstore.discard_backup(e1)
    assert existing.read_text(encoding="utf-8") == "orig\n"

    created = tmp_path / "new.txt"
    e2 = bstore.create_backup(created, tool_name="write_file")
    created.write_text("temp\n", encoding="utf-8")
    bstore.discard_backup(e2)
    assert not created.exists()


def test_b3_path_escape_suggests_relative_on_similar_root(tmp_path: Path) -> None:
    from butter.agent.profiles import detect_runtime_preflight
    from butter.permissions.guard import PathEscape

    ws = tmp_path / "ggggggg"
    ws.mkdir()
    guard = WorkspaceGuard(ws)
    typo_abs = (tmp_path / "gggggg" / "string_ops.py").as_posix()
    with pytest.raises(PathEscape) as exc_info:
        guard.resolve_inside(typo_abs)
    assert 'Did you mean "string_ops.py"?' in str(exc_info.value)

    rt = detect_runtime_preflight(ws)
    assert "Use paths relative to the workspace" in rt
    assert str(ws) not in rt


def test_b5_write_file_adds_shortening_note(tmp_path: Path) -> None:
    guard = WorkspaceGuard(tmp_path)
    wf = WriteFileTool(guard)
    target = tmp_path / "long.py"
    target.write_text("\n".join(f"x{i} = {i}" for i in range(20)) + "\n", encoding="utf-8")

    res = wf.execute({"path": "long.py", "content": "x0 = 0\n"})
    assert res.ok
    assert "replaced 20 lines with 1" in res.output


def test_item1_compute_line_stats_new_edit_noop_and_crlf() -> None:
    from butter.tools.baselines import compute_line_stats

    assert compute_line_stats("", "a\nb\nc\n") == (3, 0)
    assert compute_line_stats("1\n2\n3\n", "1\n2\n3\n4\n5\n") == (2, 0)
    assert compute_line_stats("a\nb\nc\n", "1\n2\n3\n4\n5\n") == (5, 3)
    assert compute_line_stats("same\nline\n", "same\nline\n") == (0, 0)
    assert compute_line_stats("x\r\ny\r\n", "x\r\ny\r\nz\r\n") == (1, 0)


def test_item4_build_fact_report_drops_hallucinated_summary() -> None:
    from butter.agent.profiles import build_fact_report

    rep = build_fact_report(
        goal="Create calc.py and test it",
        steps=[("done", "Create calc.py"), ("done", "Run tests")],
        files_changed=[{"path": "calc.py", "kind": "created", "added": 8, "removed": 0}],
        commands_run=[
            {
                "command": "python -m pytest -q",
                "exit_code": 0,
                "duration_s": 1.2,
                "output": "1 passed",
            }
        ],
        failures=[],
        model_summary="Ran python test_cal.py and updated existing ones.",
    )
    assert "test_cal.py" not in rep
    assert "python -m pytest -q" in rep
    assert "`calc.py` (created, +8 -0)" in rep


def test_item5_duplicate_run_command_and_refusal_nudge(tmp_path: Path) -> None:
    from butter.agent.loop import Agent, AgentConfig
    from butter.core import Message, ToolCall
    from butter.permissions import PermissionEngine
    from butter.providers.base import ChatResponse
    from butter.tools.executor import ToolExecutor
    from butter.tools.registry import ToolRegistry
    from butter.tools.shell import RunCommandTool

    class _DupCmdProvider:
        name = "fake"
        model = "fake"

        def __init__(self) -> None:
            self.calls = 0

        def chat(
            self,
            messages: list[Message],
            tools: list | None = None,
            **_kw: object,
        ) -> ChatResponse:
            self.calls += 1
            if self.calls in (1, 2):
                return ChatResponse(
                    message=Message(
                        role="assistant",
                        content="",
                        tool_calls=[
                            ToolCall(
                                id=f"c{self.calls}",
                                name="run_command",
                                arguments={"command": "python --version"},
                            )
                        ],
                    ),
                    finish_reason="tool_calls",
                )
            if self.calls == 3:
                return ChatResponse(
                    message=Message(role="assistant", content="I'm not able to assist with that."),
                    finish_reason="stop",
                )
            return ChatResponse(
                message=Message(role="assistant", content="All done."),
                finish_reason="stop",
            )

    guard = WorkspaceGuard(tmp_path)
    reg = ToolRegistry()
    reg.register(RunCommandTool(guard))
    exe = ToolExecutor(registry=reg, policy=PermissionEngine(mode="trusted"), guard=guard)
    agent = Agent(provider=_DupCmdProvider(), executor=exe, config=AgentConfig(max_turns=6))  # type: ignore[arg-type]
    res = agent.run("Check python version")
    assert res.finish_reason == "done"
    tool_msgs = [m.content for m in agent.messages if m.role == "tool"]
    assert any("Already run; no files changed since" in t for t in tool_msgs)
    user_msgs = [m.content for m in agent.messages if m.role == "user"]
    assert (
        "Use the tool results above to answer the user's question and name the source."
        in user_msgs
    )


def test_item2_baseline_accept_reject_syncs_hunks_and_counts(tmp_path: Path) -> None:
    from butter.tools.baselines import BaselineStore

    store = BaselineStore(tmp_path, session_id="s_sync")
    f = tmp_path / "calc.py"
    f.write_text("a = 1\nk1 = 0\nk2 = 0\nk3 = 0\nk4 = 0\nc = 3\n", encoding="utf-8")
    store.capture_before("calc.py", message_id="m1")
    f.write_text("a = 10\nk1 = 0\nk2 = 0\nk3 = 0\nk4 = 0\nc = 30\n", encoding="utf-8")
    entry = store.record_after("calc.py", message_id="m1")
    assert entry is not None
    assert (entry.added, entry.removed) == (2, 2)
    hunks = store.list_hunks("calc.py")
    assert len(hunks) == 2

    # Accept one hunk -> remaining hunk count updates to +1 -1
    res_h = store.accept_hunk("calc.py", hunks[0]["hunk_id"])
    assert res_h["ok"]
    pending = store.list_pending()
    assert len(pending) == 1
    assert (pending[0]["added"], pending[0]["removed"]) == (1, 1)

    # Accept whole file -> clears all remaining hunks
    res_f = store.accept_file("calc.py")
    assert res_f["ok"]
    assert store.list_hunks("calc.py") == []
    assert store.list_pending() == []

    # Reject restores baseline and clears hunks
    f2 = tmp_path / "other.py"
    f2.write_text("x = 1\n", encoding="utf-8")
    store.capture_before("other.py", message_id="m2")
    f2.write_text("x = 99\n", encoding="utf-8")
    store.record_after("other.py", message_id="m2")
    assert len(store.list_hunks("other.py")) == 1
    res_r = store.reject_file("other.py")
    assert res_r["ok"]
    assert f2.read_text(encoding="utf-8") == "x = 1\n"
    assert store.list_hunks("other.py") == []


def test_diff_without_trailing_newline_keeps_each_line_separate(tmp_path: Path) -> None:
    from butter.tools.fs_write import _render_unified_diff

    diff = _render_unified_diff("hello.py", "print('hello')", "print('world')")
    lines = diff.splitlines()
    assert "-print('hello')" in lines
    assert "+print('world')" in lines
    assert all(not (ln.startswith("-") and "+" in ln[1:]) for ln in lines)













