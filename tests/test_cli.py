"""Unit tests for Butter CLI, argument parser, and interactive/task modes."""

from __future__ import annotations

from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest

from butter import __version__
from butter.cli import (
    create_parser,
    format_tool_activity,
    main,
)
from butter.core import Message, ToolCall, ToolResult
from butter.providers.fake import FakeProvider
from butter.providers.ollama import OllamaConnectionError, OllamaModelNotFoundError


def test_version_string() -> None:
    """Test that version string is defined."""
    assert __version__ == "1.0.0rc1"


def test_parser_creation() -> None:
    """Test that parser is constructed with expected flags and arguments."""
    parser = create_parser()
    assert parser.prog == "butter"
    args = parser.parse_args(["--model", "custom-model", "my task"])
    assert args.model == "custom-model"
    assert args.task == "my task"


def test_cli_version_flag(capsys: pytest.CaptureFixture[str]) -> None:
    """Test that butter --version outputs the version string and exits 0."""
    with pytest.raises(SystemExit) as exc_info:
        main(["--version"])
    assert exc_info.value.code == 0
    captured = capsys.readouterr()
    assert "butter 1.0.0rc1" in (captured.out + captured.err)


def test_format_tool_activity_formatting() -> None:
    """Test transparent tool execution formatting for terminal display."""
    call = ToolCall(id="c1", name="read_file", arguments={"path": "src/cli.py"})

    # Successful call without truncation
    ok_res = ToolResult(ok=True, output="line1\nline2\nline3")
    formatted_ok = format_tool_activity(call, ok_res)
    assert "[tool] read_file(path='src/cli.py')" in formatted_ok
    assert "-> ok (3 lines, 17 chars)" in formatted_ok

    # Successful call with truncation
    trunc_res = ToolResult(ok=True, output="short", truncated_from=5000)
    formatted_trunc = format_tool_activity(call, trunc_res)
    assert "truncated from 5000" in formatted_trunc

    # Erroneous call
    err_res = ToolResult(ok=False, output="File not found: 'src/cli.py'\nSecond line ignored")
    formatted_err = format_tool_activity(call, err_res)
    assert "-> [error] File not found: 'src/cli.py'" in formatted_err


def test_cli_single_task_mode_happy_path(capsys: pytest.CaptureFixture[str]) -> None:
    """Test single task non-interactive execution with FakeProvider."""
    fake_provider = FakeProvider(responses=["This is a Butter task result."])

    with patch("butter.cli.OllamaProvider", return_value=fake_provider):
        exit_code = main(["Explain project purpose"])

    assert exit_code == 0
    captured = capsys.readouterr()
    assert "This is a Butter task result." in captured.out


def test_cli_single_task_stuck_exit_code(capsys: pytest.CaptureFixture[str]) -> None:
    """Test single task mode returns exit code 1 when agent gets stuck."""
    # FakeProvider returning repeated bad tool calls causing stuck state
    fake_calls = [
        Message(
            role="assistant",
            content="",
            tool_calls=[ToolCall(id=f"f_{i}", name="unknown_t", arguments={})],
        )
        for i in range(5)
    ]
    fake_provider = FakeProvider(responses=fake_calls)

    with patch("butter.cli.OllamaProvider", return_value=fake_provider):
        exit_code = main(["Will fail repeatedly"])

    assert exit_code == 1
    captured = capsys.readouterr()
    assert "Stopped after 3 failed tool calls" in captured.out


def test_cli_interactive_chat_mode(
    capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Test interactive chat session loop, welcome message, and exit handling."""
    fake_provider = FakeProvider(responses=["Hello from Butter!"])
    inputs = iter(["What can you do?", "exit"])
    monkeypatch.setattr("builtins.input", lambda _: next(inputs))

    with patch("butter.cli.OllamaProvider", return_value=fake_provider):
        exit_code = main([])

    assert exit_code == 0
    captured = capsys.readouterr()
    assert "Butter v" in captured.out
    assert "Type a prompt to begin" in captured.out
    assert "Hello from Butter!" in captured.out
    assert "Goodbye!" in captured.out


def test_cli_interactive_chat_keyboard_interrupt(
    capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Test interactive chat session gracefully handles Ctrl+C / EOF."""
    def raise_interrupt(_: str) -> Any:
        raise KeyboardInterrupt

    monkeypatch.setattr("builtins.input", raise_interrupt)

    with patch("butter.cli.OllamaProvider", return_value=FakeProvider()):
        exit_code = main(["chat"])

    assert exit_code == 0
    captured = capsys.readouterr()
    assert "Exiting Butter." in captured.out


def test_cli_ollama_connection_error_handling(capsys: pytest.CaptureFixture[str]) -> None:
    """Test friendly error output when Ollama daemon is unreachable."""
    class FailingProvider:
        name = "ollama"

        def chat(self, *args: Any, **kwargs: Any) -> Any:
            raise OllamaConnectionError(
                "Cannot reach Ollama at http://localhost:11434. "
                "Start it with 'ollama serve' or open the Ollama app."
            )

    with patch("butter.cli.OllamaProvider", return_value=FailingProvider()):
        exit_code = main(["list files"])

    assert exit_code == 1
    captured = capsys.readouterr()
    assert "Cannot reach Ollama at http://localhost:11434" in captured.err
    assert "Start it with 'ollama serve'" in captured.err


def test_cli_ollama_model_not_found_error_handling(
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Test friendly error output when model is missing."""
    class MissingModelProvider:
        name = "ollama"

        def chat(self, *args: Any, **kwargs: Any) -> Any:
            raise OllamaModelNotFoundError(
                "Model 'qwen2.5-coder:3b' is not installed in Ollama. "
                "Run: ollama pull qwen2.5-coder:3b"
            )

    with patch("butter.cli.OllamaProvider", return_value=MissingModelProvider()):
        exit_code = main(["list files"])

    assert exit_code == 1
    captured = capsys.readouterr()
    assert "Model 'qwen2.5-coder:3b' is not installed" in captured.err
    assert "ollama pull qwen2.5-coder:3b" in captured.err


def test_cli_interactive_chat_saves_and_resumes_session(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Test interactive chat persists session to disk and resumes it on next run."""
    # First run: start session, ask question, exit
    fake_provider1 = FakeProvider(responses=["First response"])
    inputs1 = iter(["First prompt", "exit"])
    monkeypatch.setattr("builtins.input", lambda _: next(inputs1))

    with patch("butter.cli.OllamaProvider", return_value=fake_provider1):
        exit_code1 = main(["--workspace", str(tmp_path)])

    assert exit_code1 == 0
    captured1 = capsys.readouterr()
    assert "[session] Started new session" in captured1.out
    assert "First response" in captured1.out

    # Verify session file was saved
    sessions_dir = tmp_path / ".butter" / "sessions"
    session_files = list(sessions_dir.glob("*.jsonl"))
    assert len(session_files) == 1

    # Second run: default butter chat resumes previous session
    fake_provider2 = FakeProvider(responses=["Second response"])
    inputs2 = iter(["Second prompt", "exit"])
    monkeypatch.setattr("builtins.input", lambda _: next(inputs2))

    with patch("butter.cli.OllamaProvider", return_value=fake_provider2):
        exit_code2 = main(["--workspace", str(tmp_path)])

    assert exit_code2 == 0
    captured2 = capsys.readouterr()
    assert "[session] Resumed session" in captured2.out
    assert "Second response" in captured2.out

    # Third run: --new flag starts fresh instead of resuming
    fake_provider3 = FakeProvider(responses=["Third response"])
    inputs3 = iter(["Third prompt", "exit"])
    monkeypatch.setattr("builtins.input", lambda _: next(inputs3))

    with patch("butter.cli.OllamaProvider", return_value=fake_provider3):
        exit_code3 = main(["--workspace", str(tmp_path), "--new"])

    assert exit_code3 == 0
    captured3 = capsys.readouterr()
    assert "[session] Started new session" in captured3.out


def test_cli_interactive_chat_corrupted_session_recovery(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Test corrupted previous session file is handled gracefully without crashing."""
    sessions_dir = tmp_path / ".butter" / "sessions"
    sessions_dir.mkdir(parents=True, exist_ok=True)
    bad_session = sessions_dir / "20261129_000000_bad.json"
    bad_session.write_text("{corrupt: json", encoding="utf-8")

    fake_provider = FakeProvider(responses=["Recovered answer"])
    inputs = iter(["Test prompt", "exit"])
    monkeypatch.setattr("builtins.input", lambda _: next(inputs))

    with patch("butter.cli.OllamaProvider", return_value=fake_provider):
        exit_code = main(["--workspace", str(tmp_path)])

    assert exit_code == 0
    captured = capsys.readouterr()
    assert "Warning: could not load previous session" in captured.out
    assert "Started new session" in captured.out


def test_terminal_stream_renderer_delta_and_interleaving() -> None:
    """TerminalStreamRenderer streams tokens and cleanly interleaves tool lines."""
    import io

    from butter.cli import TerminalStreamRenderer

    buf = io.StringIO()
    renderer = TerminalStreamRenderer(stdout=buf)

    # 1. Stream partial text (no newline)
    renderer.on_delta("Starting query...")
    assert buf.getvalue() == "Starting query..."

    # 2. Interleave tool activity: should prepend newline to avoid colliding with prior text
    call = ToolCall(id="1", name="list_files", arguments={"path": "."})
    res = ToolResult(ok=True, output="a.py\nb.py")
    renderer.on_tool_activity(call, res)

    output = buf.getvalue()
    # Ensure there is a newline between streamed text and the [tool] header
    assert "Starting query...\n\n[tool] list_files(path='.')" in output
    assert "-> ok (2 lines, 9 chars)" in output

    # 3. Stream following text
    renderer.on_delta("Found two files.")
    renderer.end_turn()

    final = buf.getvalue()
    assert final.endswith("\n")


def test_terminal_stream_renderer_cancel() -> None:
    """TerminalStreamRenderer on_cancel prints clean cancellation message."""
    import io

    from butter.cli import TerminalStreamRenderer

    buf = io.StringIO()
    renderer = TerminalStreamRenderer(stdout=buf)
    renderer.on_delta("Partial text")
    renderer.on_cancel()

    assert "Partial text\n\n[Generation cancelled by user]\n" == buf.getvalue()


def test_cli_interactive_chat_ctrl_c_during_generation(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Ctrl+C during generation cancels the turn, saves session, and stays in chat loop."""
    call_count = 0

    class InterruptingProvider:
        name = "interrupting-fake"

        def chat(self, *args: Any, **kwargs: Any) -> Any:
            nonlocal call_count
            call_count += 1
            if call_count == 1:
                # First turn: simulate user pressing Ctrl+C mid-generation
                raise KeyboardInterrupt
            # Second turn: successful response
            return FakeProvider(responses=["Second turn success"]).chat(*args, **kwargs)

    inputs = iter(["first query (will interrupt)", "second query", "exit"])
    monkeypatch.setattr("builtins.input", lambda _: next(inputs))

    with patch("butter.cli.OllamaProvider", return_value=InterruptingProvider()):
        exit_code = main(["--workspace", str(tmp_path)])

    assert exit_code == 0
    captured = capsys.readouterr()
    assert "[Generation cancelled by user]" in captured.out
    assert "Second turn success" in captured.out
    assert "Goodbye!" in captured.out

    # Verify session was still saved despite the interruption
    sessions_dir = tmp_path / ".butter" / "sessions"
    assert len(list(sessions_dir.glob("*.jsonl"))) == 1




def test_cli_editor_flags_parse() -> None:
    """Test --file and --selection flags are parsed."""
    parser = create_parser()
    args = parser.parse_args(["--file", "calc.py", "--selection", "x = 1", "Explain"])
    assert args.file == "calc.py"
    assert args.selection == "x = 1"
    assert args.task == "Explain"


def test_load_editor_context_file_and_selection(tmp_path: Path) -> None:
    """Test editor context block includes file text and selection."""
    from butter.cli import load_editor_context

    (tmp_path / "calc.py").write_text("def add(a, b):\n    return a + b\n", encoding="utf-8")
    context = load_editor_context(tmp_path, "calc.py", "return a + b")
    assert context.startswith("## Editor context")
    assert "File: calc.py" in context
    assert "def add(a, b):" in context
    assert "Selected text:" in context
    assert "return a + b" in context


def test_load_editor_context_selection_only(tmp_path: Path) -> None:
    """Test selection-only context works without a file."""
    from butter.cli import load_editor_context

    context = load_editor_context(tmp_path, None, "hello")
    assert "## Editor context" in context
    assert "Selected text:\n```\nhello\n```" in context


def test_load_editor_context_truncates_large_file(tmp_path: Path) -> None:
    """Test large files are cut to the documented limit."""
    from butter.cli import MAX_EDITOR_FILE_CHARS, load_editor_context

    (tmp_path / "big.txt").write_text("a" * (MAX_EDITOR_FILE_CHARS + 50), encoding="utf-8")
    context = load_editor_context(tmp_path, "big.txt", None)
    assert f"[truncated to first {MAX_EDITOR_FILE_CHARS} characters]" in context
    assert "a" * (MAX_EDITOR_FILE_CHARS + 1) not in context


def test_load_editor_context_errors(tmp_path: Path) -> None:
    """Test missing, outside, binary, and non-UTF8 files raise ValueError."""
    from butter.cli import load_editor_context

    with pytest.raises(ValueError, match="not found"):
        load_editor_context(tmp_path, "missing.py", None)
    with pytest.raises(ValueError, match="outside the workspace"):
        load_editor_context(tmp_path, "../outside.py", None)
    (tmp_path / "bin.dat").write_bytes(b"abc\x00def")
    with pytest.raises(ValueError, match="binary"):
        load_editor_context(tmp_path, "bin.dat", None)
    (tmp_path / "latin.txt").write_bytes(b"\xff\xfeabc")
    with pytest.raises(ValueError, match="not valid UTF-8"):
        load_editor_context(tmp_path, "latin.txt", None)
    sub = tmp_path / "sub"
    sub.mkdir()
    with pytest.raises(ValueError, match="not a file"):
        load_editor_context(tmp_path, "sub", None)


def test_cli_single_task_with_file_context(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Test --file and --selection are added to a single task."""
    (tmp_path / "calc.py").write_text("def add(a, b):\n    return a + b\n", encoding="utf-8")
    fake_provider = FakeProvider(responses=["Looks fine."])
    captured: dict[str, Any] = {}

    def fake_run(agent: Any, task: str, **kwargs: Any) -> int:
        captured["task"] = task
        return 0

    with (
        patch("butter.cli.OllamaProvider", return_value=fake_provider),
        patch("butter.cli.run_single_task", side_effect=fake_run),
    ):
        code = main(
            [
                "--workspace",
                str(tmp_path),
                "--new",
                "--file",
                "calc.py",
                "--selection",
                "return a + b",
                "Explain this",
            ]
        )
    assert code == 0
    task = captured["task"]
    assert "File: calc.py" in task
    assert "def add(a, b):" in task
    assert "Selected text:" in task
    assert task.endswith("Explain this")


def test_cli_missing_file_exits_2(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Test a bad --file path fails before the provider runs."""
    fake_provider = FakeProvider(responses=[])
    with patch("butter.cli.OllamaProvider", return_value=fake_provider):
        code = main(["--workspace", str(tmp_path), "--new", "--file", "nope.py", "Explain"])
    assert code == 2
    captured = capsys.readouterr()
    assert "not found" in captured.err


def test_cli_interactive_editor_context_first_prompt(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Test interactive mode adds editor context to the first prompt only."""
    (tmp_path / "calc.py").write_text("def add(a, b):\n    return a + b\n", encoding="utf-8")
    fake_provider = FakeProvider(responses=["first reply", "second reply"])
    prompts = iter(["first question", "second question", "exit"])
    monkeypatch.setattr("builtins.input", lambda _prompt="": next(prompts))
    with patch("butter.cli.OllamaProvider", return_value=fake_provider):
        code = main(
            [
                "--workspace",
                str(tmp_path),
                "--new",
                "--plain",
                "--file",
                "calc.py",
                "--selection",
                "return a + b",
                "chat",
            ]
        )
    assert code == 0
    assert len(fake_provider.recorded_calls) == 2
    first_user = [m for m in fake_provider.recorded_calls[0].messages if m.role == "user"]
    second_user = [m for m in fake_provider.recorded_calls[1].messages if m.role == "user"]
    assert len(first_user) == 1
    assert "Editor context" in first_user[0].content
    assert "File: calc.py" in first_user[0].content
    assert "first question" in first_user[0].content
    assert len(second_user) == 2
    assert "Editor context" in second_user[0].content
    assert second_user[1].content == "second question"
