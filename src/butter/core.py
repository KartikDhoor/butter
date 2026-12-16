"""Core data models for Butter.

Defines the fundamental dataclasses and enums used across the agent loop,
tools, permissions, and session storage: Risk, ToolCall, Message, ToolResult,
and Decision.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Literal


class Risk(str, Enum):
    """Risk classification for tools that drives permission prompts."""

    READ = "read"
    WRITE = "write"
    EXEC = "exec"
    NETWORK = "network"
    MCP = "mcp"


@dataclass(frozen=True)
class ToolCall:
    """A tool invocation requested by a model."""

    id: str
    name: str
    arguments: dict[str, Any]
    extra_content: dict[str, Any] | None = None

    def to_dict(self) -> dict[str, Any]:
        """Convert ToolCall to a serializable dictionary."""
        data: dict[str, Any] = {
            "id": self.id,
            "name": self.name,
            "arguments": self.arguments,
        }
        if self.extra_content is not None:
            data["extra_content"] = self.extra_content
        return data

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> ToolCall:
        """Construct ToolCall from a dictionary."""
        raw_extra = data.get("extra_content")
        return cls(
            id=data["id"],
            name=data["name"],
            arguments=dict(data.get("arguments", {})),
            extra_content=dict(raw_extra) if isinstance(raw_extra, dict) else None,
        )


RoleType = Literal["system", "user", "assistant", "tool"]


@dataclass
class Message:
    """A single message in the conversation history."""

    role: RoleType
    content: str = ""
    tool_calls: list[ToolCall] = field(default_factory=list)
    tool_call_id: str | None = None
    tool_name: str | None = None
    meta: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        """Convert Message to a serializable dictionary."""
        return {
            "role": self.role,
            "content": self.content,
            "tool_calls": [call.to_dict() for call in self.tool_calls],
            "tool_call_id": self.tool_call_id,
            "tool_name": self.tool_name,
            "meta": self.meta,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> Message:
        """Construct Message from a dictionary."""
        raw_tool_calls = data.get("tool_calls", [])
        tool_calls = [
            ToolCall.from_dict(call) if isinstance(call, dict) else call
            for call in raw_tool_calls
        ]
        return cls(
            role=data["role"],
            content=data.get("content", ""),
            tool_calls=tool_calls,
            tool_call_id=data.get("tool_call_id"),
            tool_name=data.get("tool_name"),
            meta=dict(data.get("meta", {})),
        )


@dataclass
class ToolResult:
    """The result of executing a tool call."""

    ok: bool
    output: str
    truncated_from: int | None = None
    changed_files: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        """Convert ToolResult to a serializable dictionary."""
        return {
            "ok": self.ok,
            "output": self.output,
            "truncated_from": self.truncated_from,
            "changed_files": list(self.changed_files),
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> ToolResult:
        """Construct ToolResult from a dictionary."""
        return cls(
            ok=bool(data["ok"]),
            output=data.get("output", ""),
            truncated_from=data.get("truncated_from"),
            changed_files=list(data.get("changed_files", [])),
        )


@dataclass(frozen=True)
class Decision:
    """The outcome of evaluating a permission check for a tool call."""

    allowed: bool
    reason: str
    remember: bool = False
    stop_task: bool = False

    def to_dict(self) -> dict[str, Any]:
        """Convert Decision to a serializable dictionary."""
        return {
            "allowed": self.allowed,
            "reason": self.reason,
            "remember": self.remember,
            "stop_task": self.stop_task,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> Decision:
        """Construct Decision from a dictionary."""
        return cls(
            allowed=bool(data["allowed"]),
            reason=str(data["reason"]),
            remember=bool(data.get("remember", False)),
            stop_task=bool(data.get("stop_task", False)),
        )
