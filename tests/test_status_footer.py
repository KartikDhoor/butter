"""Tests for the live status footer (Session 5.7)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from prompt_toolkit.input.defaults import create_pipe_input
from prompt_toolkit.output import DummyOutput
from rich.console import Console

from butter.agent import Agent, AgentConfig
from butter.cli import _agent_status_footer
from butter.core import Message
from butter.permissions import PermissionEngine
from butter.providers.base import ChatResponse, Provider
from butter.tools import ToolExecutor, ToolRegistry
from butter.ui import PromptInput, RichRenderer, format_status_footer


class _FakeProvider(Provider):
    name = "ollama"
    model = "qwen2.5-coder:7b"

    def chat(
        self,
        messages: list[Message],
        tools: list[Any],
        on_delta: Any = None,
        cancel: Any = None,
    ) -> ChatResponse:
        return ChatResponse(message=Message(role="assistant", content="ok"), finish_reason="stop")


def test_format_status_footer_and_render() -> None:
    line = format_status_footer(
        tokens_used=1200,
        window_tokens=6000,
        mode="ask",
        provider_name="ollama",
        model_name="qwen2.5-coder:3b",
    )
    assert line == "tokens: 1200/6000 (20%) | mode: ask | provider: ollama:qwen2.5-coder:3b"

    zero_win = format_status_footer(
        tokens_used=100,
        window_tokens=0,
        mode="plan",
        provider_name="gemini",
        model_name="gemini-3.5-flash-lite",
    )
    assert "(0%)" in zero_win

    console = Console(record=True, width=100, force_terminal=True)
    renderer = RichRenderer(console=console)
    renderer.render_footer(
        tokens_used=1200,
        window_tokens=6000,
        mode="trusted",
        provider_name="ollama",
        model_name="qwen2.5-coder:7b",
    )
    out = console.export_text()
    assert "tokens: 1200/6000 (20%)" in out
    assert "mode: trusted" in out
    assert "provider: ollama:qwen2.5-coder:7b" in out


def test_prompt_input_bottom_toolbar_and_agent_footer_updates(tmp_path: Path) -> None:
    reg = ToolRegistry()
    engine = PermissionEngine(mode="ask")
    executor = ToolExecutor(reg, engine, tmp_path)
    agent = Agent(
        provider=_FakeProvider(),
        executor=executor,
        config=AgentConfig(context_window_tokens=8192),
        workspace_root=tmp_path,
    )

    with create_pipe_input() as pipe_in:
        prompt_in = PromptInput(
            ptk_input=pipe_in,
            ptk_output=DummyOutput(),
            bottom_toolbar=lambda: _agent_status_footer(agent),
        )
        assert prompt_in.session.bottom_toolbar is not None

        initial = prompt_in.session.bottom_toolbar()
        assert "mode: ask" in initial
        assert "provider: ollama:qwen2.5-coder:7b" in initial
        assert "/8192" in initial

        engine.mode = "trusted"
        agent.messages.append(Message(role="user", content="hello " * 50))
        updated = prompt_in.session.bottom_toolbar()
        assert "mode: trusted" in updated
        assert updated != initial
