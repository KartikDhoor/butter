"""Characterization tests locking in current write_file, edit_file, staleness, and guard behaviour."""

from __future__ import annotations

from pathlib import Path

import pytest

from butter.permissions.guard import PathEscape, WorkspaceGuard
from butter.tools.fs_write import EditFileTool, WriteFileTool
from butter.tools.staleness import READ_STAMPS


@pytest.fixture(autouse=True)
def _reset_stamps() -> None:
    READ_STAMPS.reset()


def test_char_write_create_and_overwrite(tmp_path: Path) -> None:
    guard = WorkspaceGuard(tmp_path)
    wf = WriteFileTool(guard)

    r1 = wf.execute({"path": "sub/hello.py", "content": "x = 1\n"})
    assert r1.ok
    assert r1.changed_files == ["sub/hello.py"]
    assert (tmp_path / "sub/hello.py").read_text(encoding="utf-8") == "x = 1\n"

    r2 = wf.execute({"path": "sub/hello.py", "content": "x = 2\n"})
    assert r2.ok
    assert r2.changed_files == ["sub/hello.py"]
    assert (tmp_path / "sub/hello.py").read_text(encoding="utf-8") == "x = 2\n"


def test_char_edit_exact_trimmed_and_fuzzy(tmp_path: Path) -> None:
    guard = WorkspaceGuard(tmp_path)
    ef = EditFileTool(guard)
    target = tmp_path / "app.py"
    target.write_text("def greet():\n    return 'hello world'\n", encoding="utf-8")

    # Exact
    r1 = ef.execute({"path": "app.py", "old_text": "return 'hello world'", "new_text": "return 'hi world'"})
    assert r1.ok

    # Trimmed (leading/trailing spaces differ)
    r2 = ef.execute({"path": "app.py", "old_text": "  return 'hi world'  ", "new_text": "return 'hey world'"})
    assert r2.ok
    assert "fuzzy match applied" in r2.output

    # Fuzzy (whitespace/minor difference inside multi-line block)
    target.write_text(
        "def compute_value(alpha, beta):\n"
        "    total = alpha + beta\n"
        "    return total\n",
        encoding="utf-8",
    )
    READ_STAMPS.forget(target)
    r3 = ef.execute({
        "path": "app.py",
        "old_text": (
            "def compute_value(alpha, beta):\n"
            "    total = alpha  +  beta\n"
            "    return total"
        ),
        "new_text": (
            "def compute_value(alpha, beta):\n"
            "    total = alpha * beta\n"
            "    return total"
        ),
    })
    assert r3.ok
    assert "fuzzy match applied" in r3.output
    assert "alpha * beta" in target.read_text(encoding="utf-8")


def test_char_stale_refusal(tmp_path: Path) -> None:
    guard = WorkspaceGuard(tmp_path)
    ef = EditFileTool(guard)
    target = tmp_path / "data.py"
    target.write_text("a = 1\n", encoding="utf-8")
    READ_STAMPS.record(target)

    # External edit on disk
    target.write_text("a = 99\n", encoding="utf-8")
    res = ef.execute({"path": "data.py", "old_text": "a = 99", "new_text": "a = 100"})
    assert not res.ok
    assert "file changed on disk since last read" in res.output


def test_char_path_escape(tmp_path: Path) -> None:
    guard = WorkspaceGuard(tmp_path)
    with pytest.raises(PathEscape):
        guard.resolve_inside("../outside.txt")


def test_char_syntax_error_rollback(tmp_path: Path) -> None:
    guard = WorkspaceGuard(tmp_path)
    wf = WriteFileTool(guard)
    ef = EditFileTool(guard)
    target = tmp_path / "bad.py"
    target.write_text("x = 1\n", encoding="utf-8")

    r_write = wf.execute({"path": "bad.py", "content": "def broken(:\n    pass\n"})
    assert not r_write.ok
    assert "at line 1" in r_write.output
    assert "1 | def broken(:" in r_write.output
    assert target.read_text(encoding="utf-8") == "x = 1\n"

    r_edit = ef.execute({"path": "bad.py", "old_text": "x = 1", "new_text": "if True\n    x = 2"})
    assert not r_edit.ok
    assert "at line 1" in r_edit.output
    assert "1 | if True" in r_edit.output
    assert target.read_text(encoding="utf-8") == "x = 1\n"


def test_char_crlf_edit_preserved(tmp_path: Path) -> None:
    guard = WorkspaceGuard(tmp_path)
    ef = EditFileTool(guard)
    target = tmp_path / "win.py"
    target.write_bytes(b"a = 1\r\nb = 2\r\n")

    res = ef.execute({"path": "win.py", "old_text": "b = 2", "new_text": "b = 3"})
    assert res.ok
    assert target.read_bytes() == b"a = 1\r\nb = 3\r\n"
