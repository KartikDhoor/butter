"""Tests for Phase 9 Block B: OpenCode-style full-screen TUI state & rendering."""

from __future__ import annotations

from pathlib import Path
from queue import Queue

from butter.core import Risk, ToolCall, ToolResult
from butter.permissions import PromptChoice
from butter.providers.discovery import discover_all_models, list_gguf_models
from butter.ui.commands import SlashCommandRegistry
from butter.ui.events import (
    ContextNotice,
    EventBus,
    PermissionNeeded,
    ProviderCallFinished,
    ProviderCallStarted,
    TaskFinished,
    ThinkingDelta,
    ToolFinished,
    ToolRequested,
)
from butter.ui.fullscreen import (
    AutoReviewNeeded,
    FullScreenStatus,
    PlanUpdated,
    TranscriptStore,
    _wrap_and_slice_lines,
    filter_palette_actions,
    filter_palette_commands,
)


def test_transcript_store_collapses_thinking_and_shows_command_snippet() -> None:
    bus = EventBus()
    store = TranscriptStore()
    bus.subscribe(store.handle_event)

    store.add_user("Run main.py")
    bus.emit(ProviderCallStarted(label="Thinking"))
    bus.emit(ThinkingDelta(text="Let's run python app/main.py"))
    bus.emit(ProviderCallFinished())
    call = ToolCall(id="1", name="run_command", arguments={"command": "python app/main.py"})
    bus.emit(ToolRequested(call=call, risk=Risk.EXEC))
    bus.emit(
        ToolFinished(
            call=call,
            result=ToolResult(ok=True, output="Exit code: 0\nHello, world!\n"),
        )
    )
    bus.emit(ContextNotice(message="Compacted 4 turns"))
    bus.emit(TaskFinished(reason="done", turns=1, tool_calls_count=1, text="Done."))

    rendered = "".join(frag[1] for frag in store.render_formatted())
    # Thinking and Tool start collapsed; run_command snippet is visible inline
    assert "[+] Thinking" in rendered
    assert "[+] run_command (ok): Hello, world!" in rendered
    assert "Exit code: 0" not in rendered
    assert "1 turn(s)" in rendered
    assert "1 tool(s)" in rendered

    # Toggle Thinking & Tools expanded
    assert store.toggle_kind("thinking") is True
    assert store.toggle_kind("tool") is True
    expanded = "".join(frag[1] for frag in store.render_formatted())
    assert "[-] Thinking" in expanded
    assert "Let's run python app/main.py" in expanded
    assert "[-] run_command (ok): Hello, world!" in expanded
    assert "Exit code: 0" in expanded


def test_permission_inline_diff_and_reply_queue() -> None:
    store = TranscriptStore()
    q: Queue[PromptChoice] = Queue()
    req = PermissionNeeded(
        preview="--- a/app.py\n+++ b/app.py\n@@ -1 +1,2 @@\n+# hi\n def f():",
        risk=Risk.WRITE,
        tool_name="edit_file",
        reply=q,
    )
    store.handle_event(req)
    frags = store.render_permission_formatted()
    styles = {frag[0] for frag in frags}
    assert "class:diff-add" in styles
    assert "class:diff-hunk" in styles
    assert store.resolve_permission("y") is True
    assert q.get_nowait() == "y"
    assert store.resolve_permission("n") is False


def test_palette_filter_and_status_bar() -> None:
    reg = SlashCommandRegistry()
    reg.register("/mode", "/mode [name]", "Switch permission mode", lambda _a: None)
    reg.register("/connect", "/connect [provider]", "Save API key", lambda _a: None)
    assert len(filter_palette_commands(reg, "mode")) == 1
    assert len(filter_palette_commands(reg, "")) == 2

    status = FullScreenStatus(
        mode="plan",
        permission="auto",
        provider="ollama",
        model="qwen2.5-coder:7b",
        workspace="D:/ggggggg",
    )
    meta_text = "".join(t for _, t in status.render_card_meta())
    bar_text = "".join(t for _, t in status.render())
    assert "Plan" in meta_text
    assert "Perm: Auto" in meta_text
    assert "ollama:qwen2.5-coder:7b" in meta_text
    assert "D:/ggggggg" in bar_text
    assert "shift+tab" in bar_text
    assert "ctrl+g" in bar_text


def test_transcript_store_load_history_replaces_view() -> None:
    store = TranscriptStore()
    store.add_user("old")
    store.load_history([("user", "prev question"), ("assistant", "prev answer")])
    rendered = "".join(frag[1] for frag in store.render_formatted())
    assert "old" not in rendered
    assert "prev question" in rendered
    assert "prev answer" in rendered


def test_wrap_and_slice_lines_wraps_width_and_follows_bottom() -> None:
    frags = [("", "x" * 60 + "\n" + "\n".join(f"line {i}" for i in range(10)))]
    state = {"follow": True, "offset": 0, "max_scroll": 0}
    out = _wrap_and_slice_lines(frags, max_width=25, view_height=4, scroll_state=state)
    text = "".join(f[1] for f in out)
    # Wrapped 60-char line + 10 lines -> bottom 4 lines shown
    assert "line 9" in text
    assert "line 0" not in text
    for ln in text.splitlines():
        assert len(ln) <= 25

    # Scrolling up shows earlier lines
    state["follow"] = False
    state["offset"] = 0
    top = "".join(
        f[1] for f in _wrap_and_slice_lines(frags, max_width=25, view_height=4, scroll_state=state)
    )
    assert "x" * 25 in top
    assert "line 9" not in top


def test_discovery_lists_ollama_gguf_and_cloud_and_palette_actions(tmp_path: Path) -> None:
    gguf = tmp_path / "qwen.gguf"
    gguf.write_bytes(b"gguf")
    assert len(list_gguf_models(tmp_path)) == 1

    all_m = discover_all_models(
        "http://127.0.0.1:11434",
        models_dir=tmp_path,
        ollama_probe=lambda _u: [],
    )
    providers = {m.provider for m in all_m}
    assert {"llama", "gemini", "deepseek", "openai"}.issubset(providers)

    assert len(filter_palette_actions("model")) >= 1
    assert len(filter_palette_actions("")) >= 8


def test_copy_and_stop_buttons_render_in_transcript() -> None:
    bus = EventBus()
    store = TranscriptStore()
    bus.subscribe(store.handle_event)

    store.add_user("Create a.py")
    bus.emit(ProviderCallStarted(label="Thinking"))
    busy_text = "".join(frag[1] for frag in store.render_formatted())
    assert "Thinking..." in busy_text

    call = ToolCall(id="1", name="write_file", arguments={"path": "a.py"})
    bus.emit(ToolRequested(call=call, risk=Risk.WRITE))
    bus.emit(ToolFinished(call=call, result=ToolResult(ok=True, output="Wrote a.py")))
    bus.emit(TaskFinished(reason="done", turns=1, tool_calls_count=1, text="Created a.py"))

    done_text = "".join(frag[1] for frag in store.render_formatted())
    assert "[Copy]" in done_text

    bus.emit(PlanUpdated(steps=(("done", "Step 1"), ("active", "Step 2"), ("pending", "Step 3"))))
    assert len(store.plan_steps) == 3
    assert store.plan_steps[1] == ("active", "Step 2")

    # In Plan/Research mode (plan_steps present), only the single final [Copy] button is shown
    store2 = TranscriptStore()
    bus2 = EventBus()
    bus2.subscribe(store2.handle_event)
    store2.add_user("Planned task")
    bus2.emit(PlanUpdated(steps=(("active", "Step 1"), ("pending", "Step 2"))))
    c2 = ToolCall(id="2", name="write_file", arguments={"path": "b.py"})
    bus2.emit(ToolRequested(call=c2, risk=Risk.WRITE))
    bus2.emit(ToolFinished(call=c2, result=ToolResult(ok=True, output="Wrote b.py")))
    bus2.emit(TaskFinished(reason="done", turns=1, tool_calls_count=0, text="Intermediate"))
    assert "Intermediate" not in "".join(frag[1] for frag in store2.render_formatted())

    bus2.emit(PlanUpdated(steps=(("done", "Step 1"), ("done", "Step 2"))))
    bus2.emit(
        TaskFinished(reason="done", turns=2, tool_calls_count=1, text="Final combined summary")
    )
    rendered_final = "".join(frag[1] for frag in store2.render_formatted())
    assert "Final combined summary" in rendered_final
    assert rendered_final.count("[Copy]") == 1

    bus.emit(AutoReviewNeeded(files=("a.py", "b.py"), task_id="t1"))
    assert store.pending_auto_review is not None
    assert store.pending_auto_review.files == ("a.py", "b.py")
