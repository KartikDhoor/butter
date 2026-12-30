"""OpenCode-style full-screen TUI powered by prompt_toolkit + EventBus (Sessions 9.4-9.6)."""

from __future__ import annotations

import os
import subprocess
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
from butter.providers.discovery import ModelChoice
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
        "copy-btn": "bg:#27272a #d4d4d8",
        "stop-btn": "bg:#7f1d1d bold #fca5a5",
        "perm-header": "bg:#1c1c20 bold #fbbf24",
        "perm-bar": "bg:#1c1c20 bold #fbbf24",
        "perm-body": "bg:#1c1c20 #e4e4e7",
        "perm-btn-yes": "bg:#14532d bold #86efac",
        "perm-btn-always": "bg:#1e3a8a bold #93c5fd",
        "perm-btn-no": "bg:#7f1d1d bold #fca5a5",
        "perm-btn-stop": "bg:#27272a bold #d4d4d8",
        "perm-footer": "bg:#1c1c20 #a1a1aa",
        "palette-sel": "bg:#1e3a8a bold #ffffff",
        "palette-group": "bg:#1c1c20 bold #71717a",
        "diff-add": "bg:#052e16 #4ade80",
        "diff-del": "bg:#450a0a #f87171",
        "diff-hunk": "bg:#1c1c20 #38bdf8",
    }
)


def _copy_to_clipboard(text: str) -> bool:
    """Copy ``text`` to the system clipboard (Windows ``clip``, macOS ``pbcopy``, or ``xclip``)."""
    if not text:
        return False
    try:
        if os.name == "nt":
            subprocess.run(["clip"], input=text.encode("utf-16-le"), check=True)
            return True
        for cmd in (
            ["pbcopy"],
            ["xclip", "-selection", "clipboard"],
            ["xsel", "--clipboard", "--input"],
        ):
            try:
                subprocess.run(cmd, input=text.encode("utf-8"), check=True)
                return True
            except FileNotFoundError:
                continue
    except Exception:
        return False
    return False


@dataclass(frozen=True)
class PlanUpdated(Event):
    """Emitted when a task plan is created or a step changes status."""

    steps: tuple[tuple[str, str], ...]  # (status: "pending"|"active"|"done", label)


@dataclass(frozen=True)
class AutoReviewNeeded(Event):
    """Emitted at the end of an Auto-mode turn that modified files."""

    files: tuple[str, ...]
    task_id: str = ""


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
        self.plan_steps: list[tuple[str, str]] = []
        self.busy: bool = False
        self.busy_label: str = ""
        self.pending_permission: PermissionNeeded | None = None
        self.pending_auto_review: AutoReviewNeeded | None = None
        self._active_thinking_idx: int | None = None
        self._task_started_at: float | None = None
        self._busy_started_at: float | None = None
        self._copied_idx: int | None = None
        self._copied_until: float = 0.0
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
            self.plan_steps.clear()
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
                if (
                    event.call.name == "run_command"
                    and event.result.ok
                    and event.result.output.startswith("Exit code: ")
                    and not event.result.output.startswith("Exit code: 0\n")
                    and event.result.output.strip() != "Exit code: 0"
                ):
                    first_ln = event.result.output.splitlines()[0]
                    code_part = first_ln.replace("Exit code:", "").strip()
                    status = f"exit {code_part}"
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
            elif isinstance(event, AutoReviewNeeded):
                self.pending_auto_review = event
            elif isinstance(event, PlanUpdated):
                self.plan_steps = list(event.steps)
            elif isinstance(event, ContextNotice):
                self.entries.append(
                    TranscriptEntry(
                        kind="notice", title="Notice", body=event.message, collapsed=False
                    )
                )
            elif isinstance(event, TaskFinished):
                self.busy = False
                self.busy_label = ""
                has_active_step = any(st == "active" for st, _ in self.plan_steps)
                elapsed_txt = ""
                if self._task_started_at is not None:
                    elapsed_s = max(0.0, time.monotonic() - self._task_started_at)
                    elapsed_txt = f"{elapsed_s:.1f}s"
                    self._task_started_at = None
                if event.text and not has_active_step:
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

                    def _make_copy_tool(i: int, e: TranscriptEntry) -> Callable[[Any], None]:
                        def _on_copy(mouse_event: Any) -> None:
                            evt_name = getattr(
                                getattr(mouse_event, "event_type", None), "name", ""
                            )
                            if evt_name == "MOUSE_UP":
                                payload = f"{e.title}\n{e.body}".strip()
                                if _copy_to_clipboard(payload):
                                    self._copied_idx = i
                                    self._copied_until = time.monotonic() + 2.0
                                    inv = getattr(self, "_on_invalidate", None)
                                    if callable(inv):
                                        inv()

                        return _on_copy

                    if not entry.collapsed and entry.body:
                        for ln in entry.body.splitlines():
                            frags.append(("class:body-dim", f"    {ln}\n"))
                    if entry.kind == "tool" and not self.plan_steps:
                        is_copied = (
                            self._copied_idx == idx and time.monotonic() < self._copied_until
                        )
                        btn_lbl = " [Copied!] " if is_copied else " [Copy] "
                        btn_cls = "class:perm-btn-yes" if is_copied else "class:copy-btn"
                        frags.append((btn_cls, btn_lbl, _make_copy_tool(idx, entry)))
                        frags.append(("", "\n"))
                    frags.append(("", "\n"))
                elif entry.kind == "notice":
                    frags.append(("class:notice", f"[notice] {entry.body}\n\n"))
                else:
                    def _make_copy_ai(i: int, e: TranscriptEntry) -> Callable[[Any], None]:
                        def _on_copy(mouse_event: Any) -> None:
                            evt_name = getattr(
                                getattr(mouse_event, "event_type", None), "name", ""
                            )
                            if evt_name == "MOUSE_UP":
                                if self.plan_steps:
                                    parts = [
                                        f"{en.title}\n{en.body}".strip()
                                        for en in self.entries
                                        if en.kind == "tool"
                                    ]
                                    parts.append(e.body)
                                    payload = "\n\n".join(p for p in parts if p)
                                else:
                                    payload = e.body
                                if _copy_to_clipboard(payload):
                                    self._copied_idx = i
                                    self._copied_until = time.monotonic() + 2.0
                                    inv = getattr(self, "_on_invalidate", None)
                                    if callable(inv):
                                        inv()

                        return _on_copy

                    frags.append(("class:assistant-label", "Butter:\n"))
                    frags.append(("", f"{entry.body}\n"))
                    if entry.title and entry.title != "Butter":
                        frags.append(("class:muted", f"{entry.title}  "))
                    is_copied = self._copied_idx == idx and time.monotonic() < self._copied_until
                    btn_lbl = " [Copied!] " if is_copied else " [Copy] "
                    btn_cls = "class:perm-btn-yes" if is_copied else "class:copy-btn"
                    frags.append((btn_cls, btn_lbl, _make_copy_ai(idx, entry)))
                    frags.append(("", "\n\n"))
            if self.busy:
                elapsed = ""
                if self._busy_started_at is not None:
                    elapsed = f" ({time.monotonic() - self._busy_started_at:.1f}s)"
                frames = "|/-\\"
                frame_idx = int(time.monotonic() * 5) % len(frames)
                frags.append(
                    (
                        "class:busy",
                        f"  {frames[frame_idx]} {self.busy_label or 'Thinking'}...{elapsed}",
                    )
                )
                stop_cb = getattr(self, "_on_stop_click", None)
                if callable(stop_cb):
                    frags.append(("", "  "))
                    frags.append(("class:stop-btn", " [ Stop (Esc) ] ", stop_cb))
                frags.append(("", "\n"))
            return frags

    def render_permission_formatted(self) -> StyleAndTextTuples:
        """Render an OpenCode-style inline diff permission card with clickable pill buttons."""
        with self._lock:
            req = self.pending_permission
        if req is None:
            return []
        frags: StyleAndTextTuples = [
            ("class:perm-bar", "┃ "),
            ("class:perm-body", "\n"),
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
        frags.append(("class:perm-bar", "┃ "))
        frags.append(("class:perm-body", "\n"))
        return frags


@dataclass(frozen=True)
class PaletteAction:
    """One actionable command in the OpenCode-style Ctrl+P palette."""

    group: str
    label: str
    shortcut: str
    action_id: str  # "new" | "models" | "connect" | "mode" | "slash:/..."


DEFAULT_PALETTE_ACTIONS: tuple[PaletteAction, ...] = (
    PaletteAction("Session", "New session", "ctrl+n", "new"),
    PaletteAction("Session", "Compact history", "/compact", "slash:/compact"),
    PaletteAction("Session", "Context budget", "/context", "slash:/context"),
    PaletteAction("Session", "Clear session", "/clear", "slash:/clear"),
    PaletteAction("Models & Keys", "Switch model (Ollama / GGUF / Cloud)", "f2", "models"),
    PaletteAction(
        "Models & Keys",
        "Connect API key (Gemini / DeepSeek / Tavily)",
        "/connect",
        "connect",
    ),
    PaletteAction(
        "Modes & Safety",
        "Cycle work mode (Chat / Plan / Research / Custom)",
        "shift+tab",
        "mode",
    ),
    PaletteAction(
        "Session",
        "Set model context window (/ctx)",
        "/ctx",
        "slash:/ctx",
    ),
    PaletteAction(
        "Modes & Safety",
        "Orchestration modes (list / switch)",
        "/modes",
        "slash:/modes",
    ),
    PaletteAction(
        "Modes & Safety",
        "Create orchestration mode",
        "/modes create",
        "slash:/modes create",
    ),
    PaletteAction(
        "Workspace",
        "Workspace rules (.butter/rules)",
        "/rules",
        "slash:/rules",
    ),
    PaletteAction(
        "Workspace",
        "Tools & MCP servers",
        "/tools",
        "slash:/tools",
    ),
    PaletteAction(
        "Modes & Safety",
        "Cycle permission (Ask / Auto / Full / Locked)",
        "ctrl+g",
        "perm",
    ),
    PaletteAction("Modes & Safety", "Undo last edit", "/undo", "slash:/undo"),
    PaletteAction("Modes & Safety", "Diagnostics", "/doctor", "slash:/doctor"),
)


def filter_palette_actions(query: str) -> list[PaletteAction]:
    """Filter ``DEFAULT_PALETTE_ACTIONS`` by substring query."""
    q = query.strip().lower()
    if not q:
        return list(DEFAULT_PALETTE_ACTIONS)
    return [
        a
        for a in DEFAULT_PALETTE_ACTIONS
        if q in a.label.lower() or q in a.group.lower() or q in a.shortcut.lower()
    ]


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

    mode: str = "chat"
    permission: str = "ask"
    provider: str = "ollama"
    model: str = "qwen2.5-coder:3b"
    planner_mode: str = "off"
    tokens_text: str = "tokens: 0"
    workspace: str = ""
    extra: dict[str, Any] = field(default_factory=dict)

    def render_card_meta(
        self,
        on_mode_click: Callable[[Any], None] | None = None,
        on_perm_click: Callable[[Any], None] | None = None,
    ) -> StyleAndTextTuples:
        mode_frag: Any = (
            ("class:card-mode", f"{self.mode.capitalize()}", on_mode_click)
            if on_mode_click is not None
            else ("class:card-mode", f"{self.mode.capitalize()}")
        )
        perm_frag: Any = (
            ("class:card-mode", f"Perm: {self.permission.capitalize()}", on_perm_click)
            if on_perm_click is not None
            else ("class:card-meta", f"Perm: {self.permission.capitalize()}")
        )
        return [
            mode_frag,
            ("class:card-meta", "  ·  "),
            perm_frag,
            ("class:card-meta", f"  ·  {self.provider}:{self.model}  ·  {self.tokens_text}"),
        ]

    def render(self) -> StyleAndTextTuples:
        ws = self.workspace or "."
        return [
            ("class:status", f"  {ws}   "),
            ("class:status-key", "shift+tab"),
            ("class:status", " mode   "),
            ("class:status-key", "ctrl+g"),
            ("class:status", " perm   "),
            ("class:status-key", "ctrl+p"),
            ("class:status", " cmds   "),
            ("class:status-key", "ctrl+t"),
            ("class:status", " think   "),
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
    on_cycle_permission: Callable[[], None] | None = None,
    on_new_session: Callable[[], None] | None = None,
    sessions_fn: Callable[[], list[tuple[str, str, bool]]] | None = None,
    on_select_session: Callable[[str], list[tuple[str, str]]] | None = None,
    models_fn: Callable[[], list[ModelChoice]] | None = None,
    on_select_model: Callable[[ModelChoice], bool] | None = None,
    on_save_key: Callable[[str, str], str] | None = None,
    on_stop: Callable[[], None] | None = None,
    on_toggle_planner: Callable[[], None] | None = None,
    on_auto_undo: Callable[[str], str] | None = None,
) -> None:
    """Run the interactive OpenCode-style full-screen TUI until ``on_submit`` requests exit."""
    store = TranscriptStore()
    unsub = event_bus.subscribe(store.handle_event)

    def _trigger_stop() -> None:
        store.resolve_permission("x")
        if on_stop is not None:
            on_stop()
        app.invalidate()

    def _stop_mouse(mouse_event: Any) -> None:
        if getattr(getattr(mouse_event, "event_type", None), "name", "") == "MOUSE_UP":
            _trigger_stop()

    setattr(store, "_on_stop_click", _stop_mouse)
    setattr(store, "_on_invalidate", lambda: app.invalidate())
    palette_state: dict[str, Any] = {"active": False, "idx": 0}
    model_state: dict[str, Any] = {"active": False, "idx": 0, "items": [], "loading": False}
    key_modal: dict[str, Any] = {
        "active": False,
        "provider": "gemini",
        "providers": ("gemini", "deepseek", "openai", "tavily", "exa"),
        "p_idx": 0,
        "pending_model": None,
    }

    completer = WordCompleter(list(slash_registry.names()), ignore_case=True, sentence=True)
    input_area = TextArea(
        height=2,
        prompt="",
        style="class:input-card",
        multiline=False,
        wrap_lines=True,
        completer=completer,
    )

    key_input = TextArea(
        height=1,
        prompt="Paste API key: ",
        password=True,
        multiline=False,
        style="class:input-card",
    )

    kb = KeyBindings()
    has_perm = Condition(lambda: store.pending_permission is not None)
    has_auto_review = Condition(lambda: store.pending_auto_review is not None)
    is_palette = Condition(lambda: bool(palette_state["active"]))
    is_model_picker = Condition(lambda: bool(model_state["active"]))
    is_key_modal = Condition(lambda: bool(key_modal["active"]))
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

    @kb.add("c-g")
    def _cycle_perm(event: Any) -> None:
        if on_cycle_permission is not None:
            on_cycle_permission()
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
        model_state["active"] = False
        key_modal["active"] = False
        palette_state["active"] = not palette_state["active"]
        palette_state["idx"] = 0
        event.app.invalidate()

    def _open_model_picker() -> None:
        palette_state["active"] = False
        key_modal["active"] = False
        model_state["items"] = []
        model_state["idx"] = 0
        model_state["loading"] = True
        model_state["active"] = True
        app.invalidate()

        def _load_models() -> None:
            items = models_fn() if models_fn is not None else []
            model_state["items"] = items
            model_state["loading"] = False
            app.invalidate()

        threading.Thread(target=_load_models, daemon=True).start()

    def _open_key_modal(provider: str = "gemini", pending: ModelChoice | None = None) -> None:
        palette_state["active"] = False
        model_state["active"] = False
        providers = key_modal["providers"]
        p_idx = providers.index(provider) if provider in providers else 0
        key_modal["p_idx"] = p_idx
        key_modal["provider"] = providers[p_idx]
        key_modal["pending_model"] = pending
        key_modal["active"] = True
        key_input.text = ""
        app.layout.focus(key_input)
        app.invalidate()

    @kb.add("f2")
    def _toggle_models(event: Any) -> None:
        if model_state["active"]:
            model_state["active"] = False
            event.app.invalidate()
        else:
            _open_model_picker()

    @kb.add("escape")
    def _close_modals(event: Any) -> None:
        if palette_state["active"] or model_state["active"] or key_modal["active"]:
            palette_state["active"] = False
            model_state["active"] = False
            key_modal["active"] = False
            app.layout.focus(input_area)
            event.app.invalidate()
        elif store.busy:
            _trigger_stop()

    def _run_palette_action(act: PaletteAction) -> None:
        palette_state["active"] = False
        if act.action_id == "new":
            _trigger_new_session()
        elif act.action_id == "models":
            _open_model_picker()
        elif act.action_id == "connect":
            _open_key_modal("gemini")
        elif act.action_id == "mode":
            if on_cycle_mode is not None:
                on_cycle_mode()
        elif act.action_id == "perm":
            if on_cycle_permission is not None:
                on_cycle_permission()
        elif act.action_id == "planner_toggle":
            if on_toggle_planner is not None:
                on_toggle_planner()
            else:
                cur = status_fn().planner_mode
                nxt = "off" if cur != "off" else "on"
                on_submit(f"/planner {nxt}")
        elif act.action_id.startswith("slash:"):
            cmd = act.action_id[len("slash:") :]
            if cmd == "/clear":
                _trigger_new_session()
            else:
                on_submit(cmd)
                if cmd == "/rules":
                    input_area.text = "/rules add my-rule | "
                    input_area.buffer.cursor_position = len(input_area.text)
                    app.layout.focus(input_area)
                elif cmd == "/modes":
                    input_area.text = "/modes "
                    input_area.buffer.cursor_position = len(input_area.text)
                    app.layout.focus(input_area)
                elif cmd == "/modes create":
                    input_area.text = (
                        "/modes create my-mode | plan=ollama:qwen2.5-coder:7b | "
                        "research=ollama:qwen2.5-coder:3b | search=tavily | "
                        "work=ollama:qwen2.5-coder:3b | review=ollama:qwen2.5-coder:7b"
                    )
                    input_area.buffer.cursor_position = len(input_area.text)
                    app.layout.focus(input_area)
                elif cmd == "/ctx":
                    input_area.text = "/ctx 16384"
                    input_area.buffer.cursor_position = len(input_area.text)
                    app.layout.focus(input_area)
        app.invalidate()

    def _select_model_choice(choice: ModelChoice) -> None:
        model_state["active"] = False
        if on_select_model is not None:
            ok = on_select_model(choice)
            if not ok and choice.source == "cloud":
                _open_key_modal(choice.provider, pending=choice)
                return
        app.layout.focus(input_area)
        app.invalidate()

    @kb.add("up", filter=is_palette | is_model_picker | is_key_modal)
    def _modal_up(event: Any) -> None:
        if palette_state["active"]:
            rows = filter_palette_actions(input_area.text)
            if rows:
                palette_state["idx"] = (int(palette_state["idx"]) - 1) % len(rows)
        elif model_state["active"]:
            items = model_state["items"]
            if items:
                model_state["idx"] = (int(model_state["idx"]) - 1) % len(items)
        elif key_modal["active"]:
            providers = key_modal["providers"]
            key_modal["p_idx"] = (int(key_modal["p_idx"]) - 1) % len(providers)
            key_modal["provider"] = providers[key_modal["p_idx"]]
        event.app.invalidate()

    @kb.add("down", filter=is_palette | is_model_picker | is_key_modal)
    def _modal_down(event: Any) -> None:
        if palette_state["active"]:
            rows = filter_palette_actions(input_area.text)
            if rows:
                palette_state["idx"] = (int(palette_state["idx"]) + 1) % len(rows)
        elif model_state["active"]:
            items = model_state["items"]
            if items:
                model_state["idx"] = (int(model_state["idx"]) + 1) % len(items)
        elif key_modal["active"]:
            providers = key_modal["providers"]
            key_modal["p_idx"] = (int(key_modal["p_idx"]) + 1) % len(providers)
            key_modal["provider"] = providers[key_modal["p_idx"]]
        event.app.invalidate()

    @kb.add("enter", filter=is_palette | is_model_picker)
    def _modal_enter(event: Any) -> None:
        if palette_state["active"]:
            rows = filter_palette_actions(input_area.text)
            if rows:
                idx = min(int(palette_state["idx"]), len(rows) - 1)
                _run_palette_action(rows[idx])
        elif model_state["active"]:
            items = model_state["items"]
            if items:
                idx = min(int(model_state["idx"]), len(items) - 1)
                _select_model_choice(items[idx])

    def _accept_key(buf: Any) -> bool:
        secret = buf.text.strip()
        prov = str(key_modal["provider"])
        pending = key_modal.get("pending_model")
        key_modal["active"] = False
        app.layout.focus(input_area)
        if secret and on_save_key is not None:
            msg = on_save_key(prov, secret)
            store.add_system_message(msg)
            if isinstance(pending, ModelChoice) and on_select_model is not None:
                on_select_model(pending)
        app.invalidate()
        return False

    key_input.accept_handler = _accept_key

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
        palette_state["active"] = False
        model_state["active"] = False
        if text.strip().lower() in ("/models", "/model"):
            _open_model_picker()
            return False
        if text.strip().lower() == "/connect":
            _open_key_modal("gemini")
            return False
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
        rows = filter_palette_actions(input_area.text)
        sel = min(int(palette_state["idx"]), max(0, len(rows) - 1))
        frags: StyleAndTextTuples = [
            ("class:perm-bar", "┃ "),
            ("class:perm-header", "Commands  (↑↓ select · Enter run · Esc close)\n"),
        ]
        last_group = ""
        for idx, act in enumerate(rows):
            if act.group != last_group:
                last_group = act.group
                frags.append(("class:perm-bar", "┃ "))
                frags.append(("class:palette-group", f" {act.group}\n"))

            def _make_act_click(a: PaletteAction) -> Callable[[Any], None]:
                def _on_click(mouse_event: Any) -> None:
                    evt_name = getattr(getattr(mouse_event, "event_type", None), "name", "")
                    if evt_name == "MOUSE_UP":
                        _run_palette_action(a)

                return _on_click

            row_style = "class:palette-sel" if idx == sel else "class:perm-body"
            frags.append(("class:perm-bar", "┃ "))
            frags.append(
                (row_style, f" {act.label:<42} {act.shortcut:>14}\n", _make_act_click(act))
            )
        return frags

    def _model_picker_formatted() -> StyleAndTextTuples:
        items: list[ModelChoice] = model_state["items"]
        sel = min(int(model_state["idx"]), max(0, len(items) - 1))
        frags: StyleAndTextTuples = [
            ("class:perm-bar", "┃ "),
            ("class:perm-header", "Switch Model  (↑↓ choose · Enter select · Esc cancel)\n"),
        ]
        if model_state.get("loading"):
            frags.append(("class:perm-bar", "┃ "))
            frags.append(("class:busy", " Loading installed Ollama, GGUF & cloud models...\n"))
            return frags
        if not items:
            frags.append(("class:perm-bar", "┃ "))
            frags.append(("class:perm-body", " No models found.\n"))
            return frags
        for idx, item in enumerate(items[:14]):
            def _make_m_click(m: ModelChoice) -> Callable[[Any], None]:
                def _on_click(mouse_event: Any) -> None:
                    evt_name = getattr(getattr(mouse_event, "event_type", None), "name", "")
                    if evt_name == "MOUSE_UP":
                        _select_model_choice(m)

                return _on_click

            row_style = "class:palette-sel" if idx == sel else "class:perm-body"
            prefix = ">" if idx == sel else " "
            label = f"{prefix} {item.provider}:{item.model}"
            frags.append(("class:perm-bar", "┃ "))
            frags.append(
                (row_style, f" {label:<38} {item.detail:<20}\n", _make_m_click(item))
            )
        return frags

    def _key_modal_formatted() -> StyleAndTextTuples:
        providers = key_modal["providers"]
        cur = str(key_modal["provider"])
        frags: StyleAndTextTuples = [
            ("class:perm-bar", "┃ "),
            ("class:perm-header", "Connect API Key  (↑↓ provider · Enter save · Esc cancel)\n"),
            ("class:perm-bar", "┃ "),
        ]
        for p in providers:
            st = "class:palette-sel" if p == cur else "class:perm-body"
            frags.append((st, f" {p} "))
            frags.append(("class:perm-body", " "))
        frags.append(("class:perm-body", "\n"))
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
        frags: StyleAndTextTuples = [
            ("class:sidebar-title", " Session\n\n"),
            ("class:sidebar-title", " Context\n"),
            ("class:sidebar", f" {st.tokens_text}\n"),
            ("class:sidebar", f" work: {st.mode}\n"),
            ("class:sidebar", f" perm: {st.permission}\n"),
            ("class:sidebar", f" model: {st.model}\n"),
        ]
        with store._lock:
            steps = list(store.plan_steps)
        if steps:
            frags.append(("class:sidebar", "\n"))
            frags.append(("class:sidebar-title", " Plan\n"))
            for status, label in steps[:8]:
                prefix = "[x]" if status == "done" else ("[>]" if status == "active" else "[ ]")
                st_cls = (
                    "class:tool"
                    if status == "done"
                    else ("class:busy" if status == "active" else "class:sidebar")
                )
                wrapped = textwrap.wrap(label, width=25) or [label]
                frags.append((st_cls, f" {prefix} {wrapped[0]}\n"))
                for cont in wrapped[1:3]:
                    frags.append((st_cls, f"     {cont}\n"))
        return frags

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
        max_w = max(24, cols - 32 - 6)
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

    def _auto_review_formatted() -> StyleAndTextTuples:
        rev = store.pending_auto_review
        if rev is None:
            return []
        files_str = ", ".join(rev.files[:5])
        if len(rev.files) > 5:
            files_str += f" (+{len(rev.files) - 5} more)"

        def _accept_click(me: Any) -> None:
            if getattr(getattr(me, "event_type", None), "name", "") == "MOUSE_UP":
                store.pending_auto_review = None
                app.invalidate()

        def _undo_click(me: Any) -> None:
            if getattr(getattr(me, "event_type", None), "name", "") == "MOUSE_UP":
                tid = rev.task_id
                store.pending_auto_review = None
                if on_auto_undo is not None:
                    msg = on_auto_undo(tid)
                    store.add_system_message(msg)
                app.invalidate()

        return [
            ("class:perm-bar", "┃ "),
            ("class:perm-header", f"Auto applied changes: {files_str}   "),
            ("class:perm-btn-yes", " [ Accept ] ", _accept_click),
            ("class:perm-body", "  "),
            ("class:perm-btn-no", " [ Undo ] ", _undo_click),
            ("class:perm-body", "\n"),
        ]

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
                            content=FormattedTextControl(_auto_review_formatted),
                            wrap_lines=True,
                            style="class:perm-body",
                        ),
                        Window(width=2),
                    ]
                ),
                filter=has_auto_review,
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
            ConditionalContainer(
                content=VSplit(
                    [
                        Window(width=2),
                        Window(
                            content=FormattedTextControl(_model_picker_formatted),
                            wrap_lines=True,
                            style="class:perm-body",
                        ),
                        Window(width=2),
                    ]
                ),
                filter=is_model_picker,
            ),
            ConditionalContainer(
                content=VSplit(
                    [
                        Window(width=2),
                        HSplit(
                            [
                                Window(
                                    content=FormattedTextControl(_key_modal_formatted),
                                    wrap_lines=True,
                                    style="class:perm-body",
                                ),
                                VSplit(
                                    [
                                        Window(
                                            width=2,
                                            content=FormattedTextControl(
                                                [("class:perm-bar", "┃ ")]
                                            ),
                                        ),
                                        key_input,
                                    ]
                                ),
                            ]
                        ),
                        Window(width=2),
                    ]
                ),
                filter=is_key_modal,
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
                                            lambda: status_fn().render_card_meta(
                                                on_mode_click=lambda me: (
                                                    on_cycle_mode()
                                                    if on_cycle_mode is not None
                                                    and getattr(
                                                        getattr(me, "event_type", None),
                                                        "name",
                                                        "",
                                                    )
                                                    == "MOUSE_UP"
                                                    else None
                                                ),
                                                on_perm_click=lambda me: (
                                                    on_cycle_permission()
                                                    if on_cycle_permission is not None
                                                    and getattr(
                                                        getattr(me, "event_type", None),
                                                        "name",
                                                        "",
                                                    )
                                                    == "MOUSE_UP"
                                                    else None
                                                ),
                                            )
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
                    width=32,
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
            if store.busy or (
                store._copied_idx is not None and time.monotonic() < store._copied_until + 0.3
            ):
                app.invalidate()

    threading.Thread(target=_busy_ticker, daemon=True).start()
    try:
        app.run()
    finally:
        stop_ticker.set()
        unsub_redraw()
        unsub()
