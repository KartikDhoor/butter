"""Unit tests for Provider protocol and FakeProvider."""

import threading

import pytest

from butter.core import Message, ToolCall
from butter.providers import (
    Capabilities,
    ChatResponse,
    FakeProvider,
    Provider,
    ResponsesExhaustedError,
    Usage,
)


def test_fake_provider_satisfies_protocol() -> None:
    """Verify FakeProvider implements the Provider protocol at runtime and type level."""
    provider: Provider = FakeProvider()
    assert isinstance(provider, Provider)
    assert provider.name == "fake"
    assert provider.list_models() == ["fake-model"]
    caps = provider.capabilities()
    assert caps.tool_calling == "native"
    assert caps.streaming is True
    assert caps.max_context == 8192


def test_responses_returned_in_scripted_order() -> None:
    """Verify that multiple responses are returned in the exact scripted sequence."""
    resp1 = "Hello! How can I help?"
    resp2 = Message(
        role="assistant",
        content="",
        tool_calls=[ToolCall(id="call_1", name="list_files", arguments={"path": "."})],
    )
    resp3 = ChatResponse(
        message=Message(role="assistant", content="All done."),
        usage=Usage(prompt_tokens=20, completion_tokens=5, total_tokens=25),
        finish_reason="stop",
    )

    provider = FakeProvider(responses=[resp1, resp2, resp3])
    assert provider.remaining_responses == 3

    # Call 1: string response wrapped into ChatResponse
    call1 = provider.chat([Message(role="user", content="Hi")])
    assert call1.message.content == resp1
    assert call1.message.role == "assistant"
    assert provider.remaining_responses == 2

    # Call 2: Message wrapped into ChatResponse
    call2 = provider.chat([Message(role="user", content="List files")])
    assert call2.message == resp2
    assert len(call2.message.tool_calls) == 1
    assert call2.message.tool_calls[0].name == "list_files"
    assert provider.remaining_responses == 1

    # Call 3: Full ChatResponse returned as-is
    call3 = provider.chat([Message(role="user", content="Finish")])
    assert call3 == resp3
    assert call3.usage is not None
    assert call3.usage.total_tokens == 25
    assert provider.remaining_responses == 0


def test_call_recording_captures_messages_and_tools() -> None:
    """Verify that every call records the exact messages and tools sent."""
    provider = FakeProvider(responses=["Resp 1", "Resp 2"])

    tools = [{"name": "read_file", "parameters": {}}]
    msg1 = Message(role="system", content="You are Butter.")
    msg2 = Message(role="user", content="Read src/app.py")

    provider.chat(messages=[msg1, msg2], tools=tools)

    assert len(provider.recorded_calls) == 1
    recorded = provider.recorded_calls[0]
    assert len(recorded.messages) == 2
    assert recorded.messages[0].role == "system"
    assert recorded.messages[1].content == "Read src/app.py"
    assert recorded.tools == tools

    # Call 2 with different inputs
    msg3 = Message(role="user", content="Next question")
    provider.chat(messages=[msg3], tools=None)

    assert len(provider.recorded_calls) == 2
    assert len(provider.recorded_calls[1].messages) == 1
    assert provider.recorded_calls[1].messages[0].content == "Next question"
    assert provider.recorded_calls[1].tools is None


def test_recorded_call_is_defensive_against_caller_mutation() -> None:
    """Verify modifying the input messages list does not mutate recorded history."""
    provider = FakeProvider(responses=["Response"])
    messages = [Message(role="user", content="Initial")]

    provider.chat(messages)

    # Mutate the caller's list
    messages.append(Message(role="user", content="Appended after"))

    assert len(provider.recorded_calls[0].messages) == 1
    assert provider.recorded_calls[0].messages[0].content == "Initial"


def test_error_when_scripted_responses_exhausted() -> None:
    """Verify clear ResponsesExhaustedError when calls exceed scripted responses."""
    provider = FakeProvider(responses=["Single response"])

    # First call succeeds
    provider.chat([Message(role="user", content="Call 1")])

    # Second call must raise ResponsesExhaustedError
    with pytest.raises(ResponsesExhaustedError) as exc_info:
        provider.chat([Message(role="user", content="Call 2")])

    assert "exhausted all 1 scripted responses" in str(exc_info.value)
    assert "call #2" in str(exc_info.value)


def test_complete_convenience_helper() -> None:
    """Verify complete() helper returns Message directly."""
    provider = FakeProvider(responses=["Quick reply"])
    result = provider.complete([Message(role="user", content="Test")])
    assert isinstance(result, Message)
    assert result.content == "Quick reply"
    assert result.role == "assistant"


def test_streaming_callback_invoked() -> None:
    """Verify on_delta receives token chunks if specified."""
    chunks: list[str] = []
    provider = FakeProvider(responses=["Streamed text answer"])

    provider.chat(
        messages=[Message(role="user", content="Stream me")],
        on_delta=lambda chunk: chunks.append(chunk),
    )

    assert chunks == ["Streamed text answer"]


def test_cancellation_event_handling() -> None:
    """Verify provider handles pre-set cancellation cleanly."""
    cancel_event = threading.Event()
    cancel_event.set()

    provider = FakeProvider(responses=["Should not be consumed"])
    response = provider.chat(
        messages=[Message(role="user", content="Cancel")],
        cancel=cancel_event,
    )

    assert response.finish_reason == "cancelled"
    # Unconsumed response remains available
    assert provider.remaining_responses == 1


def test_custom_capabilities_and_models() -> None:
    """Verify provider respects custom capabilities and model name."""
    custom_caps = Capabilities(
        tool_calling="unreliable",
        streaming=False,
        max_context=4096,
        supports_system_role=False,
    )
    provider = FakeProvider(
        name="custom-fake",
        model_name="small-coder:3b",
        capabilities=custom_caps,
    )

    assert provider.name == "custom-fake"
    assert provider.list_models() == ["small-coder:3b"]
    assert provider.capabilities() == custom_caps


def test_add_response_invalid_type_raises() -> None:
    """Verify passing an unsupported response type raises TypeError."""
    provider = FakeProvider()
    with pytest.raises(TypeError, match="Unsupported response type"):
        provider.add_response(12345)  # type: ignore[arg-type]
