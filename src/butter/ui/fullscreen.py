"""OpenCode-style full-screen TUI powered by prompt_toolkit + EventBus (Sessions 9.4-9.6)."""

from __future__ import annotations

import threading
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from prompt_toolkit.application import Application
from prompt_toolkit.completion import WordCompleter
from prompt_toolkit.filters import Condition
from prompt_toolkit.formatted_text import StyleAndTextTuples
from prompt_toolkit.key_binding import KeyBindings
from prompt_toolkit.layout import ConditionalContainer, HSplit, Layout, Window
from prompt_toolkit.layout.controls import FormattedTextControl
from prompt_toolkit.widgets import TextArea

from butter.permissions import PromptChoice
from butter.ui.commands import SlashCommandRegistry
from butter.ui.events import (
    ContextNotice,
    Event,
    EventBus,
    PermissionNeeded,
    ProviderCallFinished,
    ProviderCallStarted,
    TaskFinished,
    ThinkingDelta,
    ToolFinished,
    ToolRequested,
)


@dataclass
class TranscriptEntry:
    """One collapsible or expanded block in the full-screen transcript."""

    kind: str  # "user" | "thinking" | "tool" | "assistant" | "notice"
    title: str
    body: str = ""
    collapsed: bool = False


def _output_snippet(text: str, max_len: int = 72) -> str:
    """Extract a concise single-line preview from tool stdout/output."""
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("Exit code:"):
            continue
        return line[: max_len - 3] + "..." if len(line) > max_len else line
    return ""


class TranscriptStore:
    """Pure EventBus-driven state for collapsible Thinking, Tool, and Assistant blocks."""

    def __init__(self) -> None:
        self.entries: list[TranscriptEntry] = []
        self.busy: bool = False
        self.busy_label: str = ""
        self.pending_permission: PermissionNeeded | None = None
        self._active_thinking_idx: int | None = None
        self._lock = threading.Lock()

    def add_user(self, text: str) -> None:
        with self._lock:
            self.entries.append(
                TranscriptEntry(kind="user", title="You", body=text, collapsed=False)
            )

    def add_system_message(self, text: str) -> None:
        with self._lock:
            self.entries.append(
                TranscriptEntry(kind="notice", title="System", body=text, collapsed=False)
            )

    def handle_event(self, event: Event) -> None:
        with self._lock:
            if isinstance(event, ProviderCallStarted):
                self.busy = True
                self.busy_label = event.label
                self._active_thinking_idx = None
            elif isinstance(event, ThinkingDelta):
                if self._active_thinking_idx is None:
                    self.entries.append(
                        TranscriptEntry(
                            kind="thinking",
                            title="Thinking",
                            body=event.text,
                            collapsed=True,
                        )
                    )
                    self._active_thinking_idx = len(self.entries) - 1
                else:
                    entry = self.entries[self._active_thinking_idx]
                    entry.body += event.text
                    entry.title = f"Thinking ({len(entry.body)} chars)"
            elif isinstance(event, ProviderCallFinished):
                self.busy = False
                self.busy_label = ""
                if self._active_thinking_idx is not None:
                    entry = self.entries[self._active_thinking_idx]
                    entry.title = f"Thinking ({len(entry.body)} chars)"
                self._active_thinking_idx = None
            elif isinstance(event, ToolRequested):
                self.entries.append(
                    TranscriptEntry(
                        kind="tool",
                        title=f"Running {event.call.name}...",
                        body=str(event.call.arguments),
                        collapsed=True,
                    )
                )
            elif isinstance(event, ToolFinished):
                status = "ok" if event.result.ok else "failed"
                snippet = _output_snippet(event.result.output)
                summary = f"{event.call.name} ({status})"
                if snippet:
                    summary += f": {snippet}"
                body = f"args: {event.call.arguments}\n---\n{event.result.output}"
                for idx in range(len(self.entries) - 1, -1, -1):
                    if (
                        self.entries[idx].kind == "tool"
                        and self.entries[idx].title.startswith(f"Running {event.call.name}")
                    ):
                        self.entries[idx].title = summary
                        self.entries[idx].body = body
                        break
                else:
                    self.entries.append(
                        TranscriptEntry(kind="tool", title=summary, body=body, collapsed=True)
                    )
            elif isinstance(event, PermissionNeeded):
                self.pending_permission = event
            elif isinstance(event, ContextNotice):
                self.entries.append(
                    TranscriptEntry(
                        kind="notice", title="Notice", body=event.message, collapsed=False
                    )
                )
            elif isinstance(event, TaskFinished):
                self.busy = False
                self.busy_label = ""
                if event.text:
                    self.entries.append(
                        TranscriptEntry(
                            kind="assistant",
                            title="Butter",
                            body=event.text,
                            collapsed=False,
                        )
                    )

    def toggle_kind(self, kind: str) -> bool:
        """Toggle collapsed state for all entries of ``kind`` (or latest if mixed)."""
        with self._lock:
            matching = [e for e in self.entries if e.kind == kind]
            if not matching:
                return False
            new_state = any(not e.collapsed for e in matching)
            for entry in matching:
                entry.collapsed = new_state
            return True

    def resolve_permission(self, choice: PromptChoice) -> bool:
        """Send ``choice`` to the waiting agent thread and clear the prompt."""
        with self._lock:
            req = self.pending_permission
            if req is None:
                return False
            self.pending_permission = None
        req.reply.put(choice)
        return True

    def render_formatted(self) -> StyleAndTextTuples:
        """Render the transcript as prompt_toolkit formatted text tuples."""
        with self._lock:
            if not self.entries:
                return [
                    (
                        "class:muted",
                        "Butter Full-Screen TUI — type a prompt, / for commands, "
                        "Ctrl+P palette, Ctrl+T toggle Thinking, Ctrl+E toggle Tools.\n",
                    )
                ]
            frags: StyleAndTextTuples = []
            for entry in self.entries:
                if entry.kind == "user":
                    frags.append(("class:user-label", "You > "))
                    frags.append(("", f"{entry.body}\n\n"))
                elif entry.kind in ("thinking", "tool"):
                    marker = "[+]" if entry.collapsed else "[-]"
                    style = "class:thinking" if entry.kind == "thinking" else "class:tool"
                    frags.append((style, f"{marker} {entry.title}\n"))
                    if not entry.collapsed and entry.body:
                        for ln in entry.body.splitlines():
                            frags.append(("class:body-dim", f"    {ln}\n"))
                    frags.append(("", "\n"))
                elif entry.kind == "notice":
                    frags.append(("class:notice", f"[notice] {entry.body}\n\n"))
                else:
                    frags.append(("class:assistant-label", "Butter:\n"))
                    frags.append(("", f"{entry.body}\n\n"))
            if self.busy:
                frags.append(("class:busy", f"... {self.busy_label or 'Working'} ...\n"))
            return frags

    def render_permission_formatted(self) -> StyleAndTextTuples:
        """Render inline unified diff / preview for the active PermissionNeeded."""
        with self._lock:
            req = self.pending_permission
        if req is None:
            return []
        frags: StyleAndTextTuples = [
            (
                "class:perm-header",
                f" Permission Required ({req.risk.value.upper()}) — {req.tool_name} \n",
            )
        ]
        for line in req.preview.splitlines()[:30]:
            if line.startswith("+") and not line.startswith("+++"):
                frags.append(("class:diff-add", f" {line}\n"))
            elif line.startswith("-") and not line.startswith("---"):
                frags.append(("class:diff-del", f" {line}\n"))
            elif line.startswith("@@"):
                frags.append(("class:diff-hunk", f" {line}\n"))
            else:
                frags.append(("", f" {line}\n"))
        frags.append(
            (
                "class:perm-footer",
                " [y] allow once  [n] deny  [a] always allow  [x] deny and stop ",
            )
        )
        return frags


def filter_palette_commands(
    registry: SlashCommandRegistry, query: str
) -> list[tuple[str, str]]:
    """Return ``(usage, description)`` matches for the command palette."""
    q = query.strip().lower()
    items: list[tuple[str, str]] = []
    for spec in registry.specs():
        if not q or q in spec.name.lower() or q in spec.description.lower():
            items.append((spec.usage, spec.description))
    return items


@dataclass
class FullScreenStatus:
    """Live status bar fields displayed in the full-screen TUI."""

    mode: str = "ask"
    provider: str = "ollama"
    model: str = "qwen2.5-coder:3b"
    planner_mode: str = "off"
    tokens_text: str = "tokens: 0"
    extra: dict[str, Any] = field(default_factory=dict)

    def render(self) -> StyleAndTextTuples:
        return [
            (
                "class:status",
                f" mode: {self.mode} | planner: {self.planner_mode} | "
                f"{self.provider}:{self.model} | {self.tokens_text} | "
                "[Ctrl+T] Thinking  [Ctrl+E] Tools  [Ctrl+P] Palette ",
            )
        ]


def run_fullscreen_tui(
    *,
    event_bus: EventBus,
    slash_registry: SlashCommandRegistry,
    on_submit: Callable[[str], bool],
    status_fn: Callable[[], FullScreenStatus],
) -> None:
    """Run the interactive OpenCode-style full-screen TUI until ``on_submit`` requests exit."""
    store = TranscriptStore()
    unsub = event_bus.subscribe(store.handle_event)
    palette_open: dict[str, bool] = {"active": False}

    completer = WordCompleter(list(slash_registry.names()), ignore_case=True, sentence=True)
    input_area = TextArea(
        height=3,
        prompt="butter> ",
        multiline=False,
        wrap_lines=True,
        completer=completer,
    )

    kb = KeyBindings()
    has_perm = Condition(lambda: store.pending_permission is not None)
    is_palette = Condition(lambda: palette_open["active"])

    @kb.add("c-c")
    def _exit(event: Any) -> None:
        store.resolve_permission("x")
        event.app.exit()

    @kb.add("c-t")
    def _toggle_thinking(event: Any) -> None:
        store.toggle_kind("thinking")
        event.app.invalidate()

    @kb.add("c-e")
    def _toggle_tools(event: Any) -> None:
        store.toggle_kind("tool")
        event.app.invalidate()

    @kb.add("c-p")
    def _toggle_palette(event: Any) -> None:
        palette_open["active"] = not palette_open["active"]
        event.app.invalidate()

    choices: tuple[PromptChoice, ...] = ("y", "n", "a", "x")
    for choice in choices:
        @kb.add(choice, filter=has_perm)
        def _perm_choice(event: Any, _c: PromptChoice = choice) -> None:
            store.resolve_permission(_c)
            event.app.invalidate()

    def _accept(buf: Any) -> bool:
        text = buf.text.strip()
        if not text:
            return False
        palette_open["active"] = False
        store.add_user(text)

        def _worker() -> None:
            should_exit = False
            try:
                should_exit = on_submit(text)
            finally:
                if should_exit:
                    app.exit()
                else:
                    app.invalidate()

        threading.Thread(target=_worker, daemon=True).start()
        return False

    input_area.accept_handler = _accept

    def _palette_formatted() -> StyleAndTextTuples:
        rows = filter_palette_commands(slash_registry, input_area.text)
        frags: StyleAndTextTuples = [("class:perm-header", " Command Palette (Ctrl+P close) \n")]
        for usage, desc in rows[:12]:
            frags.append(("class:tool", f"  {usage:<28} "))
            frags.append(("", f"{desc}\n"))
        return frags

    layout = Layout(
        HSplit(
            [
                Window(
                    content=FormattedTextControl(store.render_formatted),
                    wrap_lines=True,
                ),
                ConditionalContainer(
                    content=Window(
                        content=FormattedTextControl(store.render_permission_formatted),
                        wrap_lines=True,
                    ),
                    filter=has_perm,
                ),
                ConditionalContainer(
                    content=Window(
                        content=FormattedTextControl(_palette_formatted),
                        wrap_lines=True,
                    ),
                    filter=is_palette,
                ),
                input_area,
                Window(
                    height=1,
                    content=FormattedTextControl(lambda: status_fn().render()),
                ),
            ]
        ),
        focused_element=input_area,
    )

    app: Application[None] = Application(
        layout=layout,
        key_bindings=kb,
        full_screen=True,
        mouse_support=False,
    )
    try:
        app.run()
    finally:
        unsub()
