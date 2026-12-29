"""OpenCode-style full-screen TUI powered by prompt_toolkit + EventBus (Sessions 9.4-9.6)."""

from __future__ import annotations

import textwrap
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from prompt_toolkit.application import Application
from prompt_toolkit.completion import WordCompleter
from prompt_toolkit.filters import Condition
from prompt_toolkit.formatted_text import StyleAndTextTuples
from prompt_toolkit.key_binding import KeyBindings
from prompt_toolkit.layout import (
    ConditionalContainer,
    Float,
    FloatContainer,
    HSplit,
    Layout,
    VSplit,
    Window,
)
from prompt_toolkit.layout.controls import FormattedTextControl
from prompt_toolkit.mouse_events import MouseEventType
from prompt_toolkit.styles import Style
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

BUTTER_LOGO_LINES: tuple[str, ...] = (
    "█▄▄ █ █ ▀█▀ ▀█▀ █▀▀ █▀█",
    "█▄█ █▄█  █   █  ██▄ █▀▄",
)

BUTTER_TUI_STYLE = Style.from_dict(
    {
        "tab-bar": "bg:#141417 #a1a1aa",
        "tab-active": "bg:#1c1c20 bold #f4f4f5",
        "tab-plus": "bg:#141417 bold #fbbf24",
        "sidebar": "bg:#141417 #a1a1aa",
        "sidebar-title": "bg:#141417 bold #f4f4f5",
        "logo": "bold #fbbf24",
        "logo-sub": "#71717a",
        "muted": "#71717a",
        "user-label": "bold #60a5fa",
        "assistant-label": "bold #fbbf24",
        "thinking": "italic #a1a1aa",
        "tool": "#34d399",
        "body-dim": "#9ca3af",
        "notice": "#fbbf24",
        "busy": "bold #60a5fa",
        "input-card": "bg:#1c1c20 #f4f4f5",
        "input-placeholder": "bg:#1c1c20 #71717a",
        "accent-bar": "bg:#1c1c20 bold #60a5fa",
        "user-card": "bg:#1c1c20 #f4f4f5",
        "user-bar": "bg:#1c1c20 bold #60a5fa",
        "card-meta": "bg:#1c1c20 #a1a1aa",
        "card-mode": "bg:#1c1c20 bold #60a5fa",
        "status": "bg:#111114 #71717a",
        "status-key": "bg:#111114 bold #e4e4e7",
        "perm-header": "bg:#1c1c20 bold #fbbf24",
        "perm-bar": "bg:#1c1c20 bold #fbbf24",
        "perm-body": "bg:#1c1c20 #e4e4e7",
        "perm-btn-yes": "bg:#14532d bold #86efac",
        "perm-btn-always": "bg:#1e3a8a bold #93c5fd",
        "perm-btn-no": "bg:#7f1d1d bold #fca5a5",
        "perm-btn-stop": "bg:#27272a bold #d4d4d8",
        "perm-footer": "bg:#1c1c20 #a1a1aa",
        "diff-add": "bg:#052e16 #4ade80",
        "diff-del": "bg:#450a0a #f87171",
        "diff-hunk": "bg:#1c1c20 #38bdf8",
    }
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
        self._task_started_at: float | None = None
        self._busy_started_at: float | None = None
        self._lock = threading.Lock()

    def load_history(self, history: list[tuple[str, str]]) -> None:
        """Replace visible transcript with user/assistant turns from a resumed session."""
        with self._lock:
            self.entries.clear()
            self._active_thinking_idx = None
            self._task_started_at = None
            self._busy_started_at = None
            self.busy = False
            self.busy_label = ""
            for role, content in history:
                if role == "user":
                    self.entries.append(
                        TranscriptEntry(kind="user", title="You", body=content, collapsed=False)
                    )
                elif role == "assistant":
                    self.entries.append(
                        TranscriptEntry(
                            kind="assistant", title="Butter", body=content, collapsed=False
                        )
                    )

    def clear(self) -> None:
        with self._lock:
            self.entries.clear()
            self._active_thinking_idx = None
            self._task_started_at = None
            self._busy_started_at = None
            self.busy = False
            self.busy_label = ""
    def add_user(self, text: str) -> None:
        with self._lock:
            self._task_started_at = time.monotonic()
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
                self._busy_started_at = time.monotonic()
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
                elapsed_txt = ""
                if self._task_started_at is not None:
                    elapsed_s = max(0.0, time.monotonic() - self._task_started_at)
                    elapsed_txt = f"{elapsed_s:.1f}s"
                    self._task_started_at = None
                if event.text:
                    meta_parts = [p for p in (elapsed_txt, f"{event.turns} turn(s)") if p]
                    if event.tool_calls_count:
                        meta_parts.append(f"{event.tool_calls_count} tool(s)")
                    self.entries.append(
                        TranscriptEntry(
                            kind="assistant",
                            title=" · ".join(meta_parts),
                            body=event.text,
                            collapsed=False,
                        )
                    )

    def toggle_index(self, idx: int) -> None:
        with self._lock:
            if 0 <= idx < len(self.entries):
                self.entries[idx].collapsed = not self.entries[idx].collapsed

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
                frags: StyleAndTextTuples = [("", "\n\n\n")]
                for line in BUTTER_LOGO_LINES:
                    frags.append(("class:logo", f"          {line}\n"))
                frags.append(
                    (
                        "class:logo-sub",
                        "          local-first coding agent  •  no login required\n\n",
                    )
                )
                return frags
            frags = [("", "\n")]
            for idx, entry in enumerate(self.entries):
                if entry.kind == "user":
                    frags.append(("class:user-bar", "┃ "))
                    frags.append(("class:user-card", f"{entry.body}\n\n"))
                elif entry.kind in ("thinking", "tool"):
                    marker = "[+]" if entry.collapsed else "[-]"
                    style = "class:thinking" if entry.kind == "thinking" else "class:tool"

                    def _make_toggle(i: int) -> Callable[[Any], None]:
                        def _on_click(mouse_event: Any) -> None:
                            evt_name = getattr(
                                getattr(mouse_event, "event_type", None), "name", ""
                            )
                            if evt_name == "MOUSE_UP":
                                self.toggle_index(i)

                        return _on_click

                    frags.append((style, f"{marker} {entry.title}\n", _make_toggle(idx)))
                    if not entry.collapsed and entry.body:
                        for ln in entry.body.splitlines():
                            frags.append(("class:body-dim", f"    {ln}\n"))
                    frags.append(("", "\n"))
                elif entry.kind == "notice":
                    frags.append(("class:notice", f"[notice] {entry.body}\n\n"))
                else:
                    frags.append(("class:assistant-label", "Butter:\n"))
                    frags.append(("", f"{entry.body}\n"))
                    if entry.title and entry.title != "Butter":
                        frags.append(("class:muted", f"{entry.title}\n"))
                    frags.append(("", "\n"))
            if self.busy:
                elapsed = ""
                if self._busy_started_at is not None:
                    elapsed = f" ({time.monotonic() - self._busy_started_at:.1f}s)"
                frames = "|/-\\"
                frame_idx = int(time.monotonic() * 5) % len(frames)
                frags.append(
                    (
                        "class:busy",
                        f"  {frames[frame_idx]} {self.busy_label or 'Thinking'}...{elapsed}\n",
                    )
                )
            return frags

    def render_permission_formatted(self) -> StyleAndTextTuples:
        """Render an OpenCode-style inline diff permission card with clickable pill buttons."""
        with self._lock:
            req = self.pending_permission
        if req is None:
            return []
        frags: StyleAndTextTuples = [
            ("class:perm-bar", "┃ "),
            ("class:perm-header", f"Permission Required · {req.tool_name} ({req.risk.value})\n"),
        ]
        for line in req.preview.splitlines()[:20]:
            if line.startswith("+") and not line.startswith("+++"):
                frags.append(("class:perm-bar", "┃ "))
                frags.append(("class:diff-add", f" {line}\n"))
            elif line.startswith("-") and not line.startswith("---"):
                frags.append(("class:perm-bar", "┃ "))
                frags.append(("class:diff-del", f" {line}\n"))
            elif line.startswith("@@"):
                frags.append(("class:perm-bar", "┃ "))
                frags.append(("class:diff-hunk", f" {line}\n"))
            else:
                frags.append(("class:perm-bar", "┃ "))
                frags.append(("class:perm-body", f" {line}\n"))

        def _make_perm_click(c: PromptChoice) -> Callable[[Any], None]:
            def _on_click(mouse_event: Any) -> None:
                evt_name = getattr(getattr(mouse_event, "event_type", None), "name", "")
                if evt_name == "MOUSE_UP":
                    self.resolve_permission(c)

            return _on_click

        frags.append(("class:perm-bar", "┃ "))
        buttons: tuple[tuple[PromptChoice, str, str], ...] = (
            ("y", " [y] Allow once ", "class:perm-btn-yes"),
            ("a", " [a] Always allow ", "class:perm-btn-always"),
            ("n", " [n] Deny ", "class:perm-btn-no"),
            ("x", " [x] Stop ", "class:perm-btn-stop"),
        )
        for choice, label, btn_style in buttons:
            frags.append((btn_style, label, _make_perm_click(choice)))
            frags.append(("class:perm-body", "  "))
        frags.append(("class:perm-body", "\n"))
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
    workspace: str = ""
    extra: dict[str, Any] = field(default_factory=dict)

    def render_card_meta(self) -> StyleAndTextTuples:
        return [
            ("class:card-mode", f"{self.mode.capitalize()}"),
            (
                "class:card-meta",
                f"  ·  {self.provider}:{self.model}  ·  "
                f"planner: {self.planner_mode}  ·  {self.tokens_text}",
            ),
        ]

    def render(self) -> StyleAndTextTuples:
        ws = self.workspace or "."
        return [
            ("class:status", f"  {ws}   "),
            ("class:status-key", "ctrl+n"),
            ("class:status", " new   "),
            ("class:status-key", "shift+tab"),
            ("class:status", " mode   "),
            ("class:status-key", "ctrl+p"),
            ("class:status", " commands   "),
            ("class:status-key", "ctrl+t"),
            ("class:status", " thinking   "),
            ("class:status-key", "ctrl+e"),
            ("class:status", " tools "),
        ]


def _wrap_and_slice_lines(
    frags: StyleAndTextTuples,
    *,
    max_width: int,
    view_height: int,
    scroll_state: dict[str, Any],
) -> StyleAndTextTuples:
    """Hard-wrap styled fragments to ``max_width`` and slice to the active scroll viewport."""
    width = max(20, max_width)
    lines: list[list[Any]] = [[]]
    col = 0
    for frag in frags:
        style = frag[0]
        text = frag[1]
        handler = frag[2] if len(frag) > 2 else None
        parts = text.split("\n")
        for p_idx, part in enumerate(parts):
            if part:
                wrapped = textwrap.wrap(
                    part,
                    width=width - col if col < width else width,
                    break_long_words=True,
                    break_on_hyphens=False,
                    drop_whitespace=False,
                )
                if not wrapped:
                    wrapped = [part]
                for w_idx, chunk in enumerate(wrapped):
                    if w_idx > 0:
                        lines.append([])
                        col = 0
                    item: Any = (style, chunk, handler) if handler is not None else (style, chunk)
                    lines[-1].append(item)
                    col += len(chunk)
            if p_idx < len(parts) - 1:
                lines.append([])
                col = 0
    if lines and not lines[-1]:
        lines.pop()

    vh = max(3, view_height)
    max_scroll = max(0, len(lines) - vh)
    scroll_state["max_scroll"] = max_scroll
    if scroll_state.get("follow", True):
        start = max_scroll
        scroll_state["offset"] = max_scroll
    else:
        start = max(0, min(int(scroll_state.get("offset", 0)), max_scroll))
        scroll_state["offset"] = start

    visible = lines[start : start + vh]
    out: StyleAndTextTuples = []
    for row in visible:
        out.extend(row)
        out.append(("", "\n"))
    return out


def run_fullscreen_tui(
    *,
    event_bus: EventBus,
    slash_registry: SlashCommandRegistry,
    on_submit: Callable[[str], bool],
    status_fn: Callable[[], FullScreenStatus],
    on_cycle_mode: Callable[[], None] | None = None,
    on_new_session: Callable[[], None] | None = None,
    sessions_fn: Callable[[], list[tuple[str, str, bool]]] | None = None,
    on_select_session: Callable[[str], list[tuple[str, str]]] | None = None,
) -> None:
    """Run the interactive OpenCode-style full-screen TUI until ``on_submit`` requests exit."""
    store = TranscriptStore()
    unsub = event_bus.subscribe(store.handle_event)
    palette_open: dict[str, bool] = {"active": False}

    completer = WordCompleter(list(slash_registry.names()), ignore_case=True, sentence=True)
    input_area = TextArea(
        height=2,
        prompt="",
        style="class:input-card",
        multiline=False,
        wrap_lines=True,
        completer=completer,
    )

    kb = KeyBindings()
    has_perm = Condition(lambda: store.pending_permission is not None)
    is_palette = Condition(lambda: palette_open["active"])
    is_input_empty = Condition(lambda: not input_area.text)

    @kb.add("c-c")
    def _exit(event: Any) -> None:
        store.resolve_permission("x")
        event.app.exit()

    def _trigger_new_session() -> None:
        if store.busy:
            return
        store.clear()
        if on_new_session is not None:
            on_new_session()
        app.renderer.clear()
        app.invalidate()

    @kb.add("c-n")
    def _new_session_key(event: Any) -> None:
        _trigger_new_session()

    scroll_state: dict[str, Any] = {"follow": True, "offset": 0, "max_scroll": 0}

    def _scroll_by(delta: int) -> None:
        max_s = int(scroll_state["max_scroll"])
        new_off = max(0, min(int(scroll_state["offset"]) + delta, max_s))
        scroll_state["offset"] = new_off
        scroll_state["follow"] = new_off >= max_s
        app.invalidate()

    @kb.add("pageup")
    @kb.add("c-up")
    def _scroll_up_key(event: Any) -> None:
        _scroll_by(-6)

    @kb.add("pagedown")
    @kb.add("c-down")
    def _scroll_down_key(event: Any) -> None:
        _scroll_by(6)

    @kb.add("s-tab")
    def _cycle_mode(event: Any) -> None:
        if on_cycle_mode is not None:
            on_cycle_mode()
            event.app.invalidate()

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
        scroll_state["follow"] = True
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
        frags: StyleAndTextTuples = [
            ("class:perm-bar", "┃ "),
            ("class:perm-header", "Command Palette (click to fill, Ctrl+P to close)\n"),
        ]

        def _make_pick(cmd_usage: str) -> Callable[[Any], None]:
            cmd_head = cmd_usage.split()[0]

            def _on_click(mouse_event: Any) -> None:
                evt_name = getattr(getattr(mouse_event, "event_type", None), "name", "")
                if evt_name == "MOUSE_UP":
                    input_area.text = f"{cmd_head} "
                    palette_open["active"] = False
                    app.invalidate()

            return _on_click

        for usage, desc in rows[:10]:
            frags.append(("class:perm-bar", "┃ "))
            frags.append(("class:tool", f" {usage:<26} ", _make_pick(usage)))
            frags.append(("class:perm-body", f"{desc}\n", _make_pick(usage)))
        return frags

    def _trigger_select_session(sid: str) -> None:
        if store.busy or on_select_session is None:
            return
        history = on_select_session(sid)
        store.load_history(history)
        scroll_state["follow"] = True
        app.renderer.clear()
        app.invalidate()

    def _top_bar_formatted() -> StyleAndTextTuples:
        def _plus_mouse(mouse_event: Any) -> None:
            if getattr(getattr(mouse_event, "event_type", None), "name", "") == "MOUSE_UP":
                _trigger_new_session()

        tabs = sessions_fn() if sessions_fn is not None else []
        if not tabs:
            return [
                ("class:tab-active", "  Butter Session  "),
                ("class:tab-plus", " + ", _plus_mouse),
                ("class:tab-bar", "  (new: + or Ctrl+N) "),
            ]
        frags: StyleAndTextTuples = []
        for sid, label, is_active in tabs:
            def _make_tab_click(target_id: str) -> Callable[[Any], None]:
                def _on_click(mouse_event: Any) -> None:
                    evt_name = getattr(getattr(mouse_event, "event_type", None), "name", "")
                    if evt_name == "MOUSE_UP":
                        _trigger_select_session(target_id)

                return _on_click

            style = "class:tab-active" if is_active else "class:tab-bar"
            frags.append((style, f" {label} ", _make_tab_click(sid)))
            frags.append(("class:tab-bar", " "))
        frags.append(("class:tab-plus", " + ", _plus_mouse))
        return frags

    def _sidebar_formatted() -> StyleAndTextTuples:
        st = status_fn()
        return [
            ("class:sidebar-title", " Session\n\n"),
            ("class:sidebar-title", " Context\n"),
            ("class:sidebar", f" {st.tokens_text}\n"),
            ("class:sidebar", f" mode: {st.mode}\n"),
            ("class:sidebar", f" model: {st.model}\n"),
            ("class:sidebar", f" planner: {st.planner_mode}\n"),
        ]

    class _ScrollableTranscriptControl(FormattedTextControl):
        def mouse_handler(self, mouse_event: Any) -> Any:
            etype = getattr(mouse_event, "event_type", None)
            if etype == MouseEventType.SCROLL_UP:
                _scroll_by(-3)
                return None
            if etype == MouseEventType.SCROLL_DOWN:
                _scroll_by(3)
                return None
            return super().mouse_handler(mouse_event)

    def _render_viewport() -> StyleAndTextTuples:
        try:
            size = app.output.get_size()
            cols, rows = int(size.columns), int(size.rows)
        except Exception:
            cols, rows = 100, 30
        max_w = max(24, cols - 26 - 6)
        extra_h = 8 if store.pending_permission is not None else 0
        view_h = max(4, rows - 7 - extra_h)
        return _wrap_and_slice_lines(
            store.render_formatted(),
            max_width=max_w,
            view_height=view_h,
            scroll_state=scroll_state,
        )

    transcript_window = Window(
        content=_ScrollableTranscriptControl(_render_viewport),
        wrap_lines=False,
    )

    main_column = HSplit(
        [
            Window(
                height=1,
                content=FormattedTextControl(_top_bar_formatted),
                style="class:tab-bar",
            ),
            VSplit(
                [
                    Window(width=2),
                    transcript_window,
                    Window(width=2),
                ]
            ),
            ConditionalContainer(
                content=VSplit(
                    [
                        Window(width=2),
                        Window(
                            content=FormattedTextControl(store.render_permission_formatted),
                            wrap_lines=True,
                            style="class:perm-body",
                        ),
                        Window(width=2),
                    ]
                ),
                filter=has_perm,
            ),
            ConditionalContainer(
                content=VSplit(
                    [
                        Window(width=2),
                        Window(
                            content=FormattedTextControl(_palette_formatted),
                            wrap_lines=True,
                            style="class:perm-body",
                        ),
                        Window(width=2),
                    ]
                ),
                filter=is_palette,
            ),
            VSplit(
                [
                    Window(width=2),
                    VSplit(
                        [
                            Window(
                                width=2,
                                content=FormattedTextControl(
                                    [("class:accent-bar", "┃\n┃\n┃\n┃\n┃")]
                                ),
                            ),
                            HSplit(
                                [
                                    Window(height=1, style="class:input-card"),
                                    VSplit(
                                        [
                                            FloatContainer(
                                                content=input_area,
                                                floats=[
                                                    Float(
                                                        left=0,
                                                        top=0,
                                                        content=ConditionalContainer(
                                                            content=Window(
                                                                height=1,
                                                                content=FormattedTextControl(
                                                                    [
                                                                        (
                                                                            "class:input-placeholder",
                                                                            "Ask anything...",
                                                                        )
                                                                    ]
                                                                ),
                                                            ),
                                                            filter=is_input_empty,
                                                        ),
                                                    )
                                                ],
                                            ),
                                            Window(width=2, style="class:input-card"),
                                        ],
                                        height=2,
                                        style="class:input-card",
                                    ),
                                    Window(
                                        height=1,
                                        content=FormattedTextControl(
                                            lambda: status_fn().render_card_meta()
                                        ),
                                        style="class:input-card",
                                    ),
                                    Window(height=1, style="class:input-card"),
                                ]
                            ),
                        ],
                        height=5,
                        style="class:input-card",
                    ),
                    Window(width=2),
                ]
            ),
            Window(
                height=1,
                content=FormattedTextControl(lambda: status_fn().render()),
            ),
        ]
    )

    layout = Layout(
        VSplit(
            [
                main_column,
                Window(
                    width=26,
                    content=FormattedTextControl(_sidebar_formatted),
                    style="class:sidebar",
                ),
            ]
        ),
        focused_element=input_area,
    )

    app: Application[None] = Application(
        layout=layout,
        key_bindings=kb,
        style=BUTTER_TUI_STYLE,
        full_screen=True,
        mouse_support=True,
    )
    stop_ticker = threading.Event()

    def _on_bus_redraw(_event: Event) -> None:
        app.invalidate()

    unsub_redraw = event_bus.subscribe(_on_bus_redraw)

    def _busy_ticker() -> None:
        while not stop_ticker.wait(0.2):
            if store.busy:
                app.invalidate()

    threading.Thread(target=_busy_ticker, daemon=True).start()
    try:
        app.run()
    finally:
        stop_ticker.set()
        unsub_redraw()
        unsub()
