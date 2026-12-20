"""prompt_toolkit input session with history, multi-line, and slash completion (Session 5.3)."""

from __future__ import annotations

from collections.abc import Callable, Iterable
from pathlib import Path
from typing import Any

from prompt_toolkit import PromptSession
from prompt_toolkit.completion import CompleteEvent, Completer, Completion
from prompt_toolkit.document import Document
from prompt_toolkit.history import FileHistory, History, InMemoryHistory
from prompt_toolkit.key_binding import KeyBindings
from prompt_toolkit.key_binding.key_processor import KeyPressEvent

DEFAULT_SLASH_COMMANDS: tuple[str, ...] = (
    "/help",
    "/tools",
    "/rules",
    "/rule",
    "/remember",
    "/mode",
    "/provider",
    "/model",
    "/models",
    "/mcp",
    "/config",
    "/context",
    "/compact",
    "/clear",
    "/resume",
    "/sessions",
    "/undo",
    "/expand",
    "/log",
    "/preset",
    "/grants",
    "/exit",
    "/quit",
)


class SlashCompleter(Completer):
    """Completes Butter slash commands only when input starts with '/'."""

    def __init__(self, commands: Iterable[str] = DEFAULT_SLASH_COMMANDS) -> None:
        self.commands = tuple(sorted(set(commands)))

    def get_completions(
        self, document: Document, complete_event: CompleteEvent
    ) -> Iterable[Completion]:
        text = document.text_before_cursor.lstrip()
        if not text.startswith("/") or " " in text:
            return
        for cmd in self.commands:
            if cmd.startswith(text.lower()):
                yield Completion(cmd, start_position=-len(text))


def build_key_bindings() -> KeyBindings:
    """Create key bindings: Enter submits, Alt+Enter (Escape+Enter) inserts newline."""
    kb = KeyBindings()

    @kb.add("enter")
    def _submit(event: KeyPressEvent) -> None:
        event.current_buffer.validate_and_handle()

    @kb.add("escape", "enter")
    def _newline_alt(event: KeyPressEvent) -> None:
        event.current_buffer.insert_text("\n")

    @kb.add("c-j")
    def _newline_ctrl_j(event: KeyPressEvent) -> None:
        event.current_buffer.insert_text("\n")

    return kb


class PromptInput:
    """Interactive prompt wrapper using prompt_toolkit."""

    def __init__(
        self,
        history_path: Path | None = None,
        commands: Iterable[str] = DEFAULT_SLASH_COMMANDS,
        ptk_input: Any = None,
        ptk_output: Any = None,
        bottom_toolbar: Callable[[], str] | None = None,
    ) -> None:
        history: History
        if history_path is not None:
            history_path.parent.mkdir(parents=True, exist_ok=True)
            history = FileHistory(str(history_path))
        else:
            history = InMemoryHistory()

        self.completer = SlashCompleter(commands=commands)
        self.key_bindings = build_key_bindings()
        self.session: PromptSession[str] = PromptSession(
            history=history,
            completer=self.completer,
            key_bindings=self.key_bindings,
            multiline=True,
            complete_while_typing=True,
            input=ptk_input,
            output=ptk_output,
            bottom_toolbar=bottom_toolbar,
        )

    def __call__(self, prompt: str = "butter> ") -> str:
        """Read one user submission (possibly multi-line)."""
        return self.session.prompt(prompt)
