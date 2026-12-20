"""Tests for Session 5.3 prompt_toolkit input (history, multi-line, slash completion)."""

from __future__ import annotations

from pathlib import Path

from prompt_toolkit.completion import CompleteEvent
from prompt_toolkit.document import Document
from prompt_toolkit.history import FileHistory
from prompt_toolkit.input import create_pipe_input
from prompt_toolkit.keys import Keys
from prompt_toolkit.output import DummyOutput

from butter.ui import PromptInput, SlashCompleter


def test_slash_completer_matches_only_leading_slash() -> None:
    """SlashCompleter suggests commands for '/mo' and returns nothing for normal text."""
    completer = SlashCompleter()
    ev = CompleteEvent(completion_requested=True)

    matches = [c.text for c in completer.get_completions(Document("/mo", 3), ev)]
    assert matches == ["/mode", "/model", "/models"]

    assert list(completer.get_completions(Document("hello world", 11), ev)) == []
    assert list(completer.get_completions(Document("/mode ask", 9), ev)) == []


def test_prompt_input_multiline_key_bindings_and_file_history(tmp_path: Path) -> None:
    """Alt+Enter inserts newline, Enter submits, and FileHistory persists across instances."""
    from prompt_toolkit.buffer import Buffer

    hist_path = tmp_path / "history"
    with create_pipe_input() as pipe:
        prompt_in = PromptInput(
            history_path=hist_path,
            ptk_input=pipe,
            ptk_output=DummyOutput(),
        )
        buf = Buffer(history=prompt_in.session.history)
        buf.insert_text("line1")
        # Invoke the registered Escape+Enter (Alt+Enter) key binding handler
        alt_enter = next(
            b for b in prompt_in.key_bindings.bindings if tuple(b.keys) == ("escape", "c-m")
        )
        alt_enter.handler(type("E", (), {"current_buffer": buf})())  # type: ignore[arg-type]
        buf.insert_text("line2")
        assert buf.text == "line1\nline2"
        buf.history.append_string(buf.text)

    assert hist_path.exists()
    assert "line1" in hist_path.read_text(encoding="utf-8")

    # Second FileHistory loads the persisted multi-line entry
    hist2 = FileHistory(str(hist_path))
    assert list(hist2.load_history_strings()) == ["line1\nline2"]


def test_alt_enter_and_enter_key_bindings_registered() -> None:
    """Alt+Enter (escape + enter), Ctrl+J, and Enter bindings are registered on PromptInput."""
    with create_pipe_input() as pipe:
        prompt_in = PromptInput(ptk_input=pipe, ptk_output=DummyOutput())
        key_sequences = [tuple(b.keys) for b in prompt_in.key_bindings.bindings]
        assert ("escape", Keys.ControlM) in key_sequences
        assert (Keys.ControlJ,) in key_sequences
        assert (Keys.ControlM,) in key_sequences
