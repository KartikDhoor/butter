"""Unit tests for Butter core data models and serialization."""

import json
from dataclasses import FrozenInstanceError

import pytest

from butter.core import Decision, Message, Risk, ToolCall, ToolResult


class TestRiskEnum:
    """Tests for Risk enum."""

    def test_risk_values(self) -> None:
        """Verify risk class string values match the product plan."""
        assert Risk.READ.value == "read"
        assert Risk.WRITE.value == "write"
        assert Risk.EXEC.value == "exec"
        assert Risk.NETWORK.value == "network"
        assert Risk.MCP.value == "mcp"

    def test_risk_is_str_subclass(self) -> None:
        """Verify Risk members can be used as strings."""
        assert isinstance(Risk.READ, str)
        assert Risk.READ == "read"


class TestToolCall:
    """Tests for ToolCall dataclass."""

    def test_construction(self) -> None:
        """Test ToolCall creation with fields."""
        call = ToolCall(id="call_1", name="read_file", arguments={"path": "src/app.py"})
        assert call.id == "call_1"
        assert call.name == "read_file"
        assert call.arguments == {"path": "src/app.py"}

    def test_immutability(self) -> None:
        """Test that ToolCall is frozen."""
        call = ToolCall(id="call_1", name="read_file", arguments={})
        with pytest.raises((FrozenInstanceError, AttributeError)):
            call.name = "write_file"  # type: ignore[misc]

    def test_to_dict_and_from_dict(self) -> None:
        """Test dictionary serialization round-trip."""
        call = ToolCall(id="call_abc", name="edit_file", arguments={"path": "foo.py", "old": "x"})
        d = call.to_dict()
        assert d == {
            "id": "call_abc",
            "name": "edit_file",
            "arguments": {"path": "foo.py", "old": "x"},
        }
        reconstructed = ToolCall.from_dict(d)
        assert reconstructed == call

    def test_json_round_trip(self) -> None:
        """Test JSON serialization round-trip."""
        call = ToolCall(id="uuid-123", name="run_command", arguments={"command": "pytest"})
        serialized = json.dumps(call.to_dict())
        loaded = json.loads(serialized)
        assert ToolCall.from_dict(loaded) == call


class TestMessage:
    """Tests for Message dataclass."""

    def test_defaults(self) -> None:
        """Test Message default field values."""
        msg = Message(role="user")
        assert msg.role == "user"
        assert msg.content == ""
        assert msg.tool_calls == []
        assert msg.tool_call_id is None
        assert msg.tool_name is None
        assert msg.meta == {}

    def test_full_construction(self) -> None:
        """Test Message with all fields specified."""
        call = ToolCall(id="c1", name="list_files", arguments={"path": "."})
        msg = Message(
            role="assistant",
            content="Looking at files",
            tool_calls=[call],
            tool_call_id="call_0",
            tool_name="list_files",
            meta={"tokens": 150, "timestamp": "2026-11-29T19:00:00"},
        )
        assert msg.role == "assistant"
        assert msg.content == "Looking at files"
        assert msg.tool_calls == [call]
        assert msg.tool_call_id == "call_0"
        assert msg.tool_name == "list_files"
        assert msg.meta["tokens"] == 150

    def test_to_dict_and_from_dict_round_trip(self) -> None:
        """Test dictionary round-trip including nested ToolCalls."""
        call = ToolCall(id="c2", name="read_file", arguments={"path": "README.md"})
        msg = Message(
            role="assistant",
            content="Reading README",
            tool_calls=[call],
            meta={"tokens": 42},
        )
        d = msg.to_dict()
        reconstructed = Message.from_dict(d)
        assert reconstructed == msg
        assert isinstance(reconstructed.tool_calls[0], ToolCall)

    def test_json_round_trip(self) -> None:
        """Test JSON serialization round-trip for Message."""
        call1 = ToolCall(id="c1", name="search_files", arguments={"pattern": "handle_"})
        call2 = ToolCall(id="c2", name="read_file", arguments={"path": "calc.py"})
        msg = Message(
            role="assistant",
            content="Found functions",
            tool_calls=[call1, call2],
            tool_call_id=None,
            tool_name=None,
            meta={"turn": 2},
        )
        json_str = json.dumps(msg.to_dict())
        data = json.loads(json_str)
        reconstructed = Message.from_dict(data)
        assert reconstructed == msg

    def test_tool_result_role_message(self) -> None:
        """Test Message representing a tool execution result."""
        msg = Message(
            role="tool",
            content="File contents here",
            tool_call_id="call_99",
            tool_name="read_file",
        )
        d = msg.to_dict()
        assert d["role"] == "tool"
        assert d["tool_call_id"] == "call_99"
        assert d["tool_name"] == "read_file"
        assert Message.from_dict(d) == msg


class TestToolResult:
    """Tests for ToolResult dataclass."""

    def test_defaults(self) -> None:
        """Test ToolResult default values."""
        res = ToolResult(ok=True, output="success")
        assert res.ok is True
        assert res.output == "success"
        assert res.truncated_from is None
        assert res.changed_files == []

    def test_full_construction_and_dict(self) -> None:
        """Test ToolResult with truncation and changed files."""
        res = ToolResult(
            ok=False,
            output="Error: ambiguous match",
            truncated_from=12000,
            changed_files=["a.py", "b.py"],
        )
        d = res.to_dict()
        assert d["ok"] is False
        assert d["truncated_from"] == 12000
        assert d["changed_files"] == ["a.py", "b.py"]
        assert ToolResult.from_dict(d) == res


class TestDecision:
    """Tests for Decision dataclass."""

    def test_defaults(self) -> None:
        """Test Decision default values."""
        dec = Decision(allowed=True, reason="auto-read")
        assert dec.allowed is True
        assert dec.reason == "auto-read"
        assert dec.remember is False

    def test_immutability(self) -> None:
        """Test that Decision is frozen."""
        dec = Decision(allowed=False, reason="denied-by-user", remember=False)
        with pytest.raises((FrozenInstanceError, AttributeError)):
            dec.allowed = True  # type: ignore[misc]

    def test_dict_and_json_round_trip(self) -> None:
        """Test Decision dict and JSON round-trip."""
        dec = Decision(allowed=True, reason="standing-rule", remember=True)
        d = dec.to_dict()
        assert d == {
            "allowed": True,
            "reason": "standing-rule",
            "remember": True,
            "stop_task": False,
        }
        json_data = json.loads(json.dumps(d))
        assert Decision.from_dict(json_data) == dec
