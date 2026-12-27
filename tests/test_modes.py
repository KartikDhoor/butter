"""Tests for permission modes (ask/plan/trusted/locked) and per-mode tool filtering."""

from __future__ import annotations

import io
from pathlib import Path

from butter.cli import build_agent, create_parser, handle_mode_command, run_interactive_chat
from butter.core import Message, Risk, ToolCall
from butter.permissions import NeedsAsk, PermissionPolicy
from butter.providers import FakeProvider


def test_plan_mode_exposes_only_read_tools_to_model(tmp_path: Path) -> None:
    """Done when: Plan mode exposes only read tools to the model."""
    provider = FakeProvider(responses=["Here is my plan."])
    agent = build_agent(workspace_path=tmp_path, provider=provider, mode="plan")

    # System prompt lists only read tools
    sys_prompt = agent.build_system_prompt()
    assert "list_files" in sys_prompt
    assert "read_file" in sys_prompt
    assert "search_files" in sys_prompt
    assert "write_file" not in sys_prompt
    assert "edit_file" not in sys_prompt
    assert "run_command" not in sys_prompt

    res = agent.run("Make a plan")
    assert res.finish_reason == "done"
    assert len(provider.recorded_calls) == 1
    exposed_tools = provider.recorded_calls[0].tools
    assert exposed_tools is not None
    assert [t.name for t in exposed_tools] == [
        "list_files",
        "read_file",
        "search_files",
        "get_file_outline",
        "memory",
    ]
    assert all(t.risk == Risk.READ for t in exposed_tools)


def test_plan_mode_blocks_hallucinated_write_or_exec_calls(tmp_path: Path) -> None:
    provider = FakeProvider(
        responses=[
            Message(
                role="assistant",
                content="",
                tool_calls=[
                    ToolCall(
                        id="c1",
                        name="write_file",
                        arguments={"path": "x.py", "content": "x = 1"},
                    )
                ],
            ),
            Message(role="assistant", content="Cannot write in plan mode."),
        ]
    )
    agent = build_agent(workspace_path=tmp_path, provider=provider, mode="plan")
    res = agent.run("Write x.py")
    assert res.finish_reason == "done"
    assert not (tmp_path / "x.py").exists()
    tool_msgs = [m for m in res.messages if m.role == "tool"]
    assert "Blocked in plan mode" in tool_msgs[0].content


def test_trusted_and_locked_modes_behavior(tmp_path: Path) -> None:
    # Trusted: writes auto-allowed without prompting; exec still asks
    asks: list[NeedsAsk] = []
    provider_trusted = FakeProvider(
        responses=[
            Message(
                role="assistant",
                content="",
                tool_calls=[
                    ToolCall(
                        id="c1",
                        name="write_file",
                        arguments={"path": "auto.txt", "content": "ok"},
                    )
                ],
            ),
            Message(role="assistant", content="Wrote auto.txt"),
        ]
    )
    agent_trusted = build_agent(
        workspace_path=tmp_path,
        provider=provider_trusted,
        mode="trusted",
        prompt_fn=lambda ask: (asks.append(ask) or "n"),  # type: ignore[func-returns-value]
    )
    agent_trusted.run("Write auto.txt")
    assert (tmp_path / "auto.txt").read_text(encoding="utf-8") == "ok"
    assert len(asks) == 0

    # Locked: even read_file asks
    locked_asks: list[NeedsAsk] = []
    provider_locked = FakeProvider(
        responses=[
            Message(
                role="assistant",
                content="",
                tool_calls=[ToolCall(id="c2", name="read_file", arguments={"path": "auto.txt"})],
            ),
            Message(role="assistant", content="Denied in locked mode."),
        ]
    )
    agent_locked = build_agent(
        workspace_path=tmp_path,
        provider=provider_locked,
        mode="locked",
        prompt_fn=lambda ask: (locked_asks.append(ask) or "n"),  # type: ignore[func-returns-value]
    )
    agent_locked.run("Read auto.txt")
    assert len(locked_asks) == 1
    assert locked_asks[0].tool_name == "read_file"


def test_mode_command_and_mid_session_tool_filtering(tmp_path: Path) -> None:
    provider = FakeProvider(
        responses=[
            "Turn 1 in ask mode",
            "Turn 2 in plan mode",
            "Turn 3 in trusted mode",
        ]
    )
    agent = build_agent(workspace_path=tmp_path, provider=provider, mode="ask")

    # Test handle_mode_command directly
    out = io.StringIO()
    assert handle_mode_command(agent, "", output=out) is True
    assert "Current permission mode: ask" in out.getvalue()

    assert handle_mode_command(agent, "bogus", output=out) is False
    assert "Invalid permission mode" in out.getvalue()

    # Interactive chat switching /mode ask -> /mode plan -> /mode trusted
    inputs = iter(["hi", "/mode plan", "plan this", "/mode trusted", "go", "exit"])
    rc = run_interactive_chat(
        agent=agent,
        new_session=True,
        input_fn=lambda _: next(inputs),
    )
    assert rc == 0

    assert len(provider.recorded_calls) == 3
    tools_t1 = [t.name for t in (provider.recorded_calls[0].tools or [])]
    tools_t2 = [t.name for t in (provider.recorded_calls[1].tools or [])]
    tools_t3 = [t.name for t in (provider.recorded_calls[2].tools or [])]

    assert "write_file" in tools_t1
    assert tools_t2 == [
        "list_files",
        "read_file",
        "search_files",
        "get_file_outline",
        "memory",
    ]
    assert "write_file" in tools_t3

    # System prompt in messages[0] reflects latest mode
    assert "write_file" in agent.messages[0].content


def test_mode_command_non_engine_policy_and_cli_flag(tmp_path: Path) -> None:
    agent = build_agent(
        workspace_path=tmp_path,
        provider=FakeProvider(responses=["ok"]),
        policy=PermissionPolicy(),
    )
    out = io.StringIO()
    assert handle_mode_command(agent, "plan", output=out) is False
    assert "does not support mode switching" in out.getvalue()

    parser = create_parser()
    parsed = parser.parse_args(["--mode", "plan", "chat"])
    assert parsed.mode == "plan"

    # Non-PermissionEngine policy exposes all tools
    assert isinstance(agent.executor.policy, PermissionPolicy)
    res = agent.run("hello")
    assert res.finish_reason == "done"
    assert len(agent.provider.recorded_calls[0].tools or []) > 3  # type: ignore[attr-defined]
