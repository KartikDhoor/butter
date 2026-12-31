"""Tests for Phase 9 Block E: edit_file insert_line, narration nudge, multi-line slash commands."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from butter.agent.loop import Agent, AgentConfig
from butter.core import Message, ToolCall
from butter.permissions import PermissionEngine, WorkspaceGuard
from butter.providers.base import ChatResponse, Provider, Usage
from butter.tools.backups import BackupStore
from butter.tools.executor import ToolExecutor
from butter.tools.fs_write import EditFileTool
from butter.tools.read_tools import ReadFileTool
from butter.tools.registry import ToolRegistry
from butter.ui.commands import SlashCommandRegistry


class _StubProvider(Provider):
    name = "stub"
    model = "stub-model"

    def __init__(self, responses: list[ChatResponse]) -> None:
        self._responses = list(responses)
        self.calls: list[list[Message]] = []

    def chat(
        self,
        messages: list[Message],
        tools: list[dict[str, Any]] | None = None,
        on_delta: Any = None,
        cancel: Any = None,
    ) -> ChatResponse:
        self.calls.append(list(messages))
        return self._responses.pop(0)


def test_edit_file_insert_line_top_and_append(tmp_path: Path) -> None:
    target = tmp_path / "main.py"
    target.write_text("def main():\n    pass\n", encoding="utf-8")
    guard = WorkspaceGuard(tmp_path)
    backups = BackupStore(workspace_root=tmp_path)
    read_tool = ReadFileTool(guard=guard)
    edit_tool = EditFileTool(guard=guard, backup_store=backups)

    read_tool.execute({"path": "main.py"})
    preview_top = edit_tool.preview(
        {"path": "main.py", "old_text": "", "new_text": "# hello world", "insert_line": 1}
    )
    assert "+# hello world" in preview_top

    res_top = edit_tool.execute(
        {"path": "main.py", "old_text": "", "new_text": "# hello world", "insert_line": 1}
    )
    assert res_top.ok
    assert target.read_text(encoding="utf-8").startswith("# hello world\ndef main():")

    read_tool.execute({"path": "main.py"})
    res_end = edit_tool.execute(
        {"path": "main.py", "old_text": "", "new_text": "# end", "insert_line": 4}
    )
    assert res_end.ok
    assert target.read_text(encoding="utf-8").endswith("# end\n")


def test_edit_file_insert_line_errors_and_empty_old_text_hint(tmp_path: Path) -> None:
    target = tmp_path / "a.py"
    target.write_text("x = 1\n", encoding="utf-8")
    guard = WorkspaceGuard(tmp_path)
    read_tool = ReadFileTool(guard=guard)
    edit_tool = EditFileTool(guard=guard, backup_store=BackupStore(workspace_root=tmp_path))

    read_tool.execute({"path": "a.py"})
    res_append = edit_tool.execute({"path": "a.py", "old_text": "", "new_text": "# hi"})
    assert res_append.ok
    assert "# hi" in target.read_text(encoding="utf-8")

    res_both_empty = edit_tool.execute({"path": "a.py", "old_text": "", "new_text": ""})
    assert not res_both_empty.ok
    assert "cannot both be empty" in res_both_empty.output

    res_oob = edit_tool.execute(
        {"path": "a.py", "old_text": "", "new_text": "# hi", "insert_line": 99}
    )
    assert not res_oob.ok
    assert "out of range" in res_oob.output

    res_bool = edit_tool.execute(
        {"path": "a.py", "old_text": "", "new_text": "# hi", "insert_line": True}
    )
    assert not res_bool.ok
    assert "must be an integer" in res_bool.output


def test_slash_registry_dispatch_lines_multiline() -> None:
    reg = SlashCommandRegistry()
    seen: list[str] = []
    reg.register("/mode", "/mode", "Mode", lambda arg: seen.append(f"mode:{arg}") and None)
    reg.register("/grants", "/grants", "Grants", lambda arg: seen.append(f"grants:{arg}") and None)
    reg.register("/exit", "/exit", "Exit", lambda _arg: False)

    handled, should_exit, unknown = reg.dispatch_lines("/mode\n  /grants clear\n/bogus")
    assert handled is True
    assert should_exit is False
    assert seen == ["mode:", "grants:clear"]
    assert unknown == ["/bogus"]

    handled_exit, should_exit_2, _ = reg.dispatch_lines("/mode\n/exit")
    assert handled_exit is True
    assert should_exit_2 is True

    # Non-slash multiline prose is not split as slash commands.
    handled_prose, _, _ = reg.dispatch_lines("/mode\nhello world")
    assert handled_prose is False


def test_agent_nudges_empty_fence_and_narration(tmp_path: Path) -> None:
    guard = WorkspaceGuard(tmp_path)
    reg = ToolRegistry()
    reg.register(ReadFileTool(guard=guard))
    (tmp_path / "note.txt").write_text("hi\n", encoding="utf-8")

    # 1. Empty code fence nudged once, then tool call succeeds
    provider = _StubProvider(
        [
            ChatResponse(
                message=Message(role="assistant", content="```sh\n\n```"),
                usage=Usage(prompt_tokens=10, completion_tokens=5),
            ),
            ChatResponse(
                message=Message(
                    role="assistant",
                    content="",
                    tool_calls=[ToolCall(id="1", name="read_file", arguments={"path": "note.txt"})],
                ),
                usage=Usage(prompt_tokens=12, completion_tokens=8),
            ),
            ChatResponse(
                message=Message(role="assistant", content="Read note.txt."),
                usage=Usage(prompt_tokens=15, completion_tokens=4),
            ),
        ]
    )
    executor = ToolExecutor(
        registry=reg,
        policy=PermissionEngine(mode="ask"),
        guard=guard,
    )
    agent = Agent(
        provider=provider,
        executor=executor,
        config=AgentConfig(max_turns=5),
    )
    res = agent.run("Read note.txt")
    assert res.finish_reason == "done"
    assert res.tool_calls_count == 1
    assert "You did not emit a tool call" in provider.calls[1][-1].content

    # 2. Narration without tool call nudged once
    provider2 = _StubProvider(
        [
            ChatResponse(
                message=Message(role="assistant", content="I'll use the read_file tool."),
                usage=Usage(prompt_tokens=10, completion_tokens=5),
            ),
            ChatResponse(
                message=Message(role="assistant", content="Done."),
                usage=Usage(prompt_tokens=12, completion_tokens=3),
            ),
        ]
    )
    executor2 = ToolExecutor(
        registry=reg,
        policy=PermissionEngine(mode="ask"),
        guard=guard,
    )
    agent2 = Agent(
        provider=provider2,
        executor=executor2,
        config=AgentConfig(max_turns=5),
    )
    res2 = agent2.run("Read note.txt")
    assert res2.finish_reason == "done"
    assert len(provider2.calls) == 2
