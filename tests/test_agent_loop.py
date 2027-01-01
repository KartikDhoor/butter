"""Unit tests for the Agent reason-act loop using FakeProvider."""

from __future__ import annotations

import threading
from pathlib import Path

import pytest

from butter.agent import Agent, AgentConfig
from butter.core import Message, ToolCall, ToolResult
from butter.permissions import PermissionPolicy, WorkspaceGuard
from butter.providers import ChatResponse, FakeProvider
from butter.tools import ToolExecutor, create_default_registry


@pytest.fixture
def workspace_fixture(tmp_path: Path) -> tuple[WorkspaceGuard, Path]:
    ws = tmp_path / "agent_ws"
    ws.mkdir()
    (ws / "main.py").write_text("print('hello from butter')", encoding="utf-8")
    (ws / "notes.txt").write_text("TODO: ship v1.0", encoding="utf-8")
    guard = WorkspaceGuard(root=ws)
    return guard, ws


def create_test_agent(
    provider: FakeProvider,
    guard: WorkspaceGuard,
    config: AgentConfig | None = None,
) -> Agent:
    registry = create_default_registry(guard=guard)
    policy = PermissionPolicy()
    executor = ToolExecutor(registry=registry, policy=policy, guard=guard)
    return Agent(provider=provider, executor=executor, config=config, workspace_root=guard.root)


class TestAgentLoopCore:
    """Tests for the reason-act loop against FakeProvider."""

    def test_single_turn_direct_text_response(
        self, workspace_fixture: tuple[WorkspaceGuard, Path]
    ) -> None:
        guard, _ = workspace_fixture
        provider = FakeProvider(responses=["Direct answer without tools."])
        agent = create_test_agent(provider=provider, guard=guard)

        result = agent.run("What is 2 + 2?")

        assert result.finish_reason == "done"
        assert result.turns == 1
        assert result.text == "Direct answer without tools."
        assert str(result) == "Direct answer without tools."
        assert result.tool_calls_count == 0

        # Verify history: system + user + assistant
        assert len(result.messages) == 3
        assert result.messages[0].role == "system"
        assert "You are Butter" in result.messages[0].content
        assert result.messages[1].role == "user"
        assert result.messages[1].content == "What is 2 + 2?"
        assert result.messages[2].role == "assistant"
        assert result.messages[2].content == "Direct answer without tools."

    def test_one_tool_call_feedback_and_final_answer(
        self, workspace_fixture: tuple[WorkspaceGuard, Path]
    ) -> None:
        guard, _ = workspace_fixture
        # Script 2 turns: Turn 1 calls list_files, Turn 2 answers
        resp1 = Message(
            role="assistant",
            content="",
            tool_calls=[ToolCall(id="call_list_1", name="list_files", arguments={"path": "."})],
        )
        resp2 = Message(
            role="assistant",
            content="I found main.py and notes.txt in the workspace.",
        )

        provider = FakeProvider(responses=[resp1, resp2])
        agent = create_test_agent(provider=provider, guard=guard)

        result = agent.run("What files are in this project?")

        assert result.finish_reason == "done"
        assert result.turns == 2
        assert result.tool_calls_count == 1
        assert "main.py" in result.text

        # Verify message sequence structure and roles
        # [system, user, assistant(tool_call), tool(result), assistant(final)]
        assert len(result.messages) == 5
        assert result.messages[0].role == "system"
        assert result.messages[1].role == "user"
        assert result.messages[2].role == "assistant"
        assert len(result.messages[2].tool_calls) == 1
        assert result.messages[3].role == "tool"
        assert result.messages[3].tool_call_id == "call_list_1"
        assert result.messages[3].tool_name == "list_files"
        assert "main.py" in result.messages[3].content
        assert result.messages[4].role == "assistant"
        assert result.messages[4].content == resp2.content

    def test_multiple_sequential_tool_calls(
        self, workspace_fixture: tuple[WorkspaceGuard, Path]
    ) -> None:
        guard, _ = workspace_fixture
        # Turn 1: list_files
        resp1 = Message(
            role="assistant",
            content="",
            tool_calls=[ToolCall(id="c1", name="list_files", arguments={"path": "."})],
        )
        # Turn 2: read_file
        resp2 = Message(
            role="assistant",
            content="",
            tool_calls=[ToolCall(id="c2", name="read_file", arguments={"path": "notes.txt"})],
        )
        # Turn 3: final answer
        resp3 = Message(
            role="assistant",
            content="The notes file says: TODO: ship v1.0.",
        )

        provider = FakeProvider(responses=[resp1, resp2, resp3])
        agent = create_test_agent(provider=provider, guard=guard)

        result = agent.run("Check the notes file.")

        assert result.finish_reason == "done"
        assert result.turns == 3
        assert result.tool_calls_count == 2
        assert "TODO: ship v1.0" in result.text

        # Roles sequence check
        roles = [m.role for m in result.messages]
        assert roles == ["system", "user", "assistant", "tool", "assistant", "tool", "assistant"]

    def test_unknown_tool_name_handled_gracefully(
        self, workspace_fixture: tuple[WorkspaceGuard, Path]
    ) -> None:
        guard, _ = workspace_fixture
        # Turn 1: model hallucinates a non-existent tool
        resp1 = Message(
            role="assistant",
            content="",
            tool_calls=[ToolCall(id="c_bad", name="magic_wand", arguments={"foo": "bar"})],
        )
        # Turn 2: model sees error feedback and explains
        resp2 = Message(
            role="assistant",
            content="I apologize, magic_wand is not an available tool.",
        )

        provider = FakeProvider(responses=[resp1, resp2])
        agent = create_test_agent(provider=provider, guard=guard)

        result = agent.run("Cast a spell.")

        assert result.finish_reason == "done"
        assert result.turns == 2
        assert result.tool_calls_count == 1
        # Tool result message contains unknown tool error
        tool_msg = result.messages[3]
        assert tool_msg.role == "tool"
        assert "Unknown tool 'magic_wand'" in tool_msg.content
        assert tool_msg.meta.get("ok") is False

    def test_max_turns_cap_stops_runaway_loop_without_exception(
        self, workspace_fixture: tuple[WorkspaceGuard, Path]
    ) -> None:
        guard, _ = workspace_fixture
        # Script continuous tool calls that exceed max_turns
        runaway_responses = [
            Message(
                role="assistant",
                content=f"calling turn {i}",
                tool_calls=[ToolCall(id=f"c_{i}", name="list_files", arguments={"path": "."})],
            )
            for i in range(10)
        ]

        provider = FakeProvider(responses=runaway_responses)
        config = AgentConfig(max_turns=3)
        agent = create_test_agent(provider=provider, guard=guard, config=config)

        result = agent.run("Loop continuously.")

        assert result.finish_reason == "turn_limit"
        assert result.turns == 3
        assert "Reached the 3-turn limit" in result.text
        assert "Say 'continue' to keep going" in result.text

    def test_consecutive_failures_triggers_stuck_stop(
        self, workspace_fixture: tuple[WorkspaceGuard, Path]
    ) -> None:
        guard, _ = workspace_fixture
        # Script consecutive invalid calls
        failing_responses = [
            Message(
                role="assistant",
                content="",
                tool_calls=[ToolCall(id=f"fail_{i}", name="unknown_t", arguments={})],
            )
            for i in range(5)
        ]

        provider = FakeProvider(responses=failing_responses)
        config = AgentConfig(max_failures=2, max_turns=10)
        agent = create_test_agent(provider=provider, guard=guard, config=config)

        result = agent.run("Fail repeatedly.")

        assert result.finish_reason == "stuck"
        assert "Stopped after 2 failed tool calls" in result.text
        assert "Unknown tool 'unknown_t'" in result.text

    def test_cancellation_event_stops_execution(
        self, workspace_fixture: tuple[WorkspaceGuard, Path]
    ) -> None:
        guard, _ = workspace_fixture
        provider = FakeProvider(responses=["Should not be reached."])
        agent = create_test_agent(provider=provider, guard=guard)

        cancel = threading.Event()
        cancel.set()  # pre-cancelled

        result = agent.run("Cancel immediately.", cancel_event=cancel)
        assert result.finish_reason == "cancelled"
        assert result.text == "Cancelled."

    def test_system_prompt_includes_workspace_and_tools(
        self, workspace_fixture: tuple[WorkspaceGuard, Path]
    ) -> None:
        guard, root = workspace_fixture
        agent = create_test_agent(provider=FakeProvider(), guard=guard)

        prompt = agent.build_system_prompt()
        assert "You are Butter" in prompt
        assert f"Workspace folder: {root.name}" in prompt
        assert root.as_posix() not in prompt
        assert "list_files: List files and directories" in prompt
        assert "read_file: Read text file contents" in prompt
        assert "search_files: Search file contents" in prompt

    def test_system_prompt_override_in_config(
        self, workspace_fixture: tuple[WorkspaceGuard, Path]
    ) -> None:
        guard, _ = workspace_fixture
        config = AgentConfig(system_prompt_override="Custom system prompt.")
        agent = create_test_agent(provider=FakeProvider(), guard=guard, config=config)
        assert agent.build_system_prompt() == "Custom system prompt."

    def test_multi_turn_conversation_continuation(
        self, workspace_fixture: tuple[WorkspaceGuard, Path]
    ) -> None:
        guard, _ = workspace_fixture
        provider = FakeProvider(responses=["Answer 1.", "Answer 2."])
        agent = create_test_agent(provider=provider, guard=guard)

        # Turn 1
        res1 = agent.run("Question 1", reset=True)
        assert res1.text == "Answer 1."
        assert len(agent.messages) == 3

        # Turn 2: continue without reset
        res2 = agent.run("Question 2", reset=False)
        assert res2.text == "Answer 2."
        # Now 5 messages: system, user1, assistant1, user2, assistant2
        assert len(agent.messages) == 5
        assert agent.messages[3].role == "user"
        assert agent.messages[3].content == "Question 2"
        assert agent.messages[4].role == "assistant"
        assert agent.messages[4].content == "Answer 2."

    def test_workspace_root_inference(
        self, workspace_fixture: tuple[WorkspaceGuard, Path]
    ) -> None:
        guard, root = workspace_fixture
        registry = create_default_registry(guard=guard)
        executor_with_guard = ToolExecutor(
            registry=registry, policy=PermissionPolicy(), guard=guard
        )

        # Inferred from executor.guard
        agent1 = Agent(provider=FakeProvider(), executor=executor_with_guard)
        assert agent1.workspace_root == root

        # Explicit workspace_root overrides executor.guard.root
        other_root = root.parent / "explicit_ws"
        other_root.mkdir()
        agent2 = Agent(
            provider=FakeProvider(),
            executor=executor_with_guard,
            workspace_root=other_root,
        )
        assert agent2.workspace_root == other_root.resolve()

    def test_streaming_on_delta_callback(
        self, workspace_fixture: tuple[WorkspaceGuard, Path]
    ) -> None:
        """Agent.run delivers tokens progressively via on_delta callback."""
        guard, _ = workspace_fixture
        provider = FakeProvider(
            responses=["Hello streamed world"],
            chunk_streaming=True,
        )
        agent = create_test_agent(provider=provider, guard=guard)

        deltas: list[str] = []
        result = agent.run("Hi", on_delta=lambda d: deltas.append(d))

        assert result.finish_reason == "done"
        assert len(deltas) > 1
        assert "".join(deltas).strip() == "Hello streamed world"

    def test_streaming_cancellation_mid_stream(
        self, workspace_fixture: tuple[WorkspaceGuard, Path]
    ) -> None:
        """Cancellation event triggered mid-stream cleanly aborts the loop."""
        guard, _ = workspace_fixture
        provider = FakeProvider(
            responses=["One two three four five six seven eight nine ten"],
            chunk_streaming=True,
        )
        agent = create_test_agent(provider=provider, guard=guard)

        cancel_event = threading.Event()
        deltas: list[str] = []

        def on_delta(delta: str) -> None:
            deltas.append(delta)
            if len(deltas) >= 3:
                cancel_event.set()

        result = agent.run("Stream", cancel_event=cancel_event, on_delta=on_delta)

        assert result.finish_reason == "cancelled"
        assert len(deltas) >= 3
        assert len(deltas) < 10

    def test_interleaved_streaming_and_tool_activity(
        self, workspace_fixture: tuple[WorkspaceGuard, Path]
    ) -> None:
        """Interleaved tool calls and streaming deliver in exact sequential order."""
        guard, root = workspace_fixture
        (root / "sample.txt").write_text("sample content", encoding="utf-8")

        # Turn 1: tool call
        resp1 = Message(
            role="assistant",
            content="",
            tool_calls=[
                ToolCall(id="c1", name="read_file", arguments={"path": "sample.txt"})
            ],
        )
        # Turn 2: streamed answer
        resp2 = Message(
            role="assistant",
            content="Read sample content successfully",
        )

        provider = FakeProvider(responses=[resp1, resp2], chunk_streaming=True)
        agent = create_test_agent(provider=provider, guard=guard)

        events: list[str] = []

        def on_tool(call: ToolCall, res: ToolResult) -> None:
            events.append(f"tool:{call.name}:{res.ok}")

        def on_delta(delta: str) -> None:
            events.append(f"delta:{delta}")

        result = agent.run(
            "Read it",
            on_tool_activity=on_tool,
            on_delta=on_delta,
        )

        assert result.finish_reason == "done"
        # Tool event must occur before the delta events of turn 2
        assert events[0] == "tool:read_file:True"
        assert all(e.startswith("delta:") for e in events[1:])

    def test_repeated_identical_calls_inject_hint_and_allow_recovery(
        self, workspace_fixture: tuple[WorkspaceGuard, Path]
    ) -> None:
        """After 3 identical consecutive calls, inject a repeat hint into the tool message."""
        guard, _ = workspace_fixture
        dup_call = ToolCall(id="c_dup", name="list_files", arguments={"path": "."})
        responses = [
            Message(role="assistant", content="", tool_calls=[dup_call]),
            Message(role="assistant", content="", tool_calls=[dup_call]),
            Message(role="assistant", content="", tool_calls=[dup_call]),
            Message(role="assistant", content="Concluding after seeing the hint."),
        ]
        provider = FakeProvider(responses=responses)
        agent = create_test_agent(provider=provider, guard=guard)

        result = agent.run("List files")

        assert result.finish_reason == "done"
        assert result.turns == 4
        assert result.tool_calls_count == 3
        assert "Concluding after seeing the hint." in result.text

        tool_messages = [m for m in result.messages if m.role == "tool"]
        assert len(tool_messages) == 3
        assert "already called list_files" not in tool_messages[0].content
        assert "already called list_files" not in tool_messages[1].content
        assert "You have already called list_files with these exact arguments 3 times" in (
            tool_messages[2].content
        )

    def test_repeated_identical_calls_halt_as_stuck(
        self, workspace_fixture: tuple[WorkspaceGuard, Path]
    ) -> None:
        """If the model repeats the same call a 4th time past the hint, halt with stuck."""
        guard, _ = workspace_fixture
        dup_call = ToolCall(id="c_loop", name="search_files", arguments={"pattern": "butter"})
        responses = [
            Message(role="assistant", content="", tool_calls=[dup_call]),
            Message(role="assistant", content="", tool_calls=[dup_call]),
            Message(role="assistant", content="", tool_calls=[dup_call]),
            Message(role="assistant", content="", tool_calls=[dup_call]),
            Message(role="assistant", content="Should never reach this turn."),
        ]
        provider = FakeProvider(responses=responses)
        agent = create_test_agent(provider=provider, guard=guard)

        result = agent.run("Search forever")

        assert result.finish_reason == "stuck"
        assert result.turns == 4
        assert result.tool_calls_count == 3
        assert "4 identical consecutive calls" in result.text
        assert "search_files" in result.text

    def test_different_args_reset_repeat_counter(
        self, workspace_fixture: tuple[WorkspaceGuard, Path]
    ) -> None:
        """Calls with different arguments reset the consecutive identical counter."""
        guard, _ = workspace_fixture
        c_main = ToolCall(id="c1", name="read_file", arguments={"path": "main.py"})
        c_notes = ToolCall(id="c2", name="read_file", arguments={"path": "notes.txt"})
        responses = [
            Message(role="assistant", content="", tool_calls=[c_main]),
            Message(role="assistant", content="", tool_calls=[c_main]),
            Message(role="assistant", content="", tool_calls=[c_notes]),
            Message(role="assistant", content="", tool_calls=[c_main]),
            Message(role="assistant", content="Done with varied calls."),
        ]
        provider = FakeProvider(responses=responses)
        agent = create_test_agent(provider=provider, guard=guard)

        result = agent.run("Read files")

        assert result.finish_reason == "done"
        assert result.tool_calls_count == 4
        tool_messages = [m for m in result.messages if m.role == "tool"]
        assert all("already called" not in m.content for m in tool_messages)

    def test_streaming_suppresses_raw_tool_call_json_and_tags(
        self, workspace_fixture: tuple[WorkspaceGuard, Path]
    ) -> None:
        """Streamed raw JSON or <function_name> blocks are suppressed when tool_calls exist."""
        guard, _ = workspace_fixture
        resp1 = Message(
            role="assistant",
            content='{"name": "list_files", "arguments": {"path": "."}}',
            tool_calls=[ToolCall(id="c1", name="list_files", arguments={"path": "."})],
        )
        resp2 = Message(
            role="assistant",
            content='<function_name>: search_files\n<arguments>: {"pattern": "TODO"}',
            tool_calls=[ToolCall(id="c2", name="search_files", arguments={"pattern": "TODO"})],
        )
        resp3 = Message(
            role="assistant",
            content="Found main.py and notes.txt.",
        )

        provider = FakeProvider(responses=[resp1, resp2, resp3], chunk_streaming=True)
        agent = create_test_agent(provider=provider, guard=guard)

        deltas: list[str] = []
        result = agent.run("Explore", on_delta=deltas.append)

        assert result.finish_reason == "done"
        streamed = "".join(deltas)
        assert '{"name"' not in streamed
        assert "<function_name>" not in streamed
        assert streamed == "Found main.py and notes.txt."

    def test_streaming_flushes_buffered_text_when_no_tool_calls(
        self, workspace_fixture: tuple[WorkspaceGuard, Path]
    ) -> None:
        """Buffered text starting with '{' or code fence flushes if the turn is plain text."""
        guard, _ = workspace_fixture
        resp = Message(
            role="assistant",
            content='{"example": "plain json answer"}',
            tool_calls=[],
        )
        provider = FakeProvider(responses=[resp], chunk_streaming=True)
        agent = create_test_agent(provider=provider, guard=guard)

        deltas: list[str] = []
        result = agent.run("Show example JSON", on_delta=deltas.append)

        assert result.finish_reason == "done"
        assert "".join(deltas) == '{"example": "plain json answer"}'

    def test_streaming_handles_leading_whitespace_and_midstream_tool_block(
        self, workspace_fixture: tuple[WorkspaceGuard, Path]
    ) -> None:
        """Leading whitespace flushes with prose; mid-stream tool blocks are buffered."""
        guard, _ = workspace_fixture
        from butter.agent.loop import _ToolCallStreamBuffer

        emitted: list[str] = []
        buf = _ToolCallStreamBuffer(emitted.append)
        buf.on_delta("")
        buf.on_delta("   ")
        buf.on_delta("Checking:\n")
        buf.on_delta('<function_name>: list_files\n<arguments>: {"path": "."}')
        buf.finalize(has_tool_calls=True)

        assert "".join(emitted) == "   Checking:\n"

    @pytest.mark.parametrize("raw_reason", ["length", "MAX_TOKENS", "max_tokens"])
    def test_length_finish_reason_marks_truncated_and_notifies(
        self, workspace_fixture: tuple[WorkspaceGuard, Path], raw_reason: str
    ) -> None:
        """A length/MAX_TOKENS stop is not reported as done and shows a clear notice."""
        guard, _ = workspace_fixture
        provider = FakeProvider(
            responses=[
                ChatResponse(
                    message=Message(role="assistant", content="Here are"),
                    finish_reason=raw_reason,
                )
            ]
        )
        agent = create_test_agent(provider=provider, guard=guard)
        notices: list[str] = []

        result = agent.run("Explain config.py", on_notice=notices.append)

        assert result.finish_reason == "truncated"
        assert result.provider_finish_reason == raw_reason
        assert result.text.startswith("Here are")
        assert "Answer truncated" in result.text
        assert f"finish_reason={raw_reason}" in result.text
        assert notices and "Answer truncated" in notices[0]




