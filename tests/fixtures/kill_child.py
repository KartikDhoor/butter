"""Child process for the Session 4.7 hard-kill test.

Usage: python kill_child.py <workspace>

Runs the real agent loop with a fake provider and a slow tool, appending every
message to a JSONL session file. The parent kills this process at a random
point and then loads the file with the crash-safe loader.
"""

from __future__ import annotations

import sys
import time
from pathlib import Path

from butter.cli import build_agent
from butter.core import Message, Risk, ToolCall, ToolResult
from butter.providers import FakeProvider
from butter.session import SessionStore
from butter.tools.base import Tool


class SlowTool(Tool):
    """A read-only tool that sleeps, so the parent has time to kill mid-task."""

    def __init__(self) -> None:
        super().__init__(
            name="slow_tool",
            description="Sleeps briefly, then returns a fixed line.",
            description_short="Sleeps briefly.",
            risk=Risk.READ,
            parameters={
                "type": "object",
                "properties": {"n": {"type": "integer"}},
                "required": ["n"],
            },
        )

    def execute(self, args: dict[str, object], context: object = None) -> ToolResult:
        time.sleep(0.15)
        return ToolResult(ok=True, output=f"slept {args.get('n')}")


def main() -> int:
    workspace = Path(sys.argv[1])
    store = SessionStore(workspace=workspace)
    session_id = store.create_session_id()
    writer = store.open_writer(session_id, provider="fake", model="fake-model")

    turns = 12
    responses: list[Message | str] = [
        Message(
            role="assistant",
            content="",
            tool_calls=[ToolCall(id=f"c{i}", name="slow_tool", arguments={"n": i})],
        )
        for i in range(turns)
    ]
    responses.append("all done")

    agent = build_agent(
        workspace_path=workspace,
        provider=FakeProvider(responses=responses),
        mode="trusted",
    )
    agent.executor.registry.register(SlowTool())
    agent.on_message = writer.append_message

    print(session_id, flush=True)
    for i in range(turns):
        agent.run(f"task {i}", reset=(i == 0))
        writer.ensure(agent.messages)
    return 0


if __name__ == "__main__":
    sys.exit(main())
