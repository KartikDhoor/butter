"""Example: add a custom Butter tool in about 30 lines and run it through the executor.

Run from the repository root:

    python examples/custom_tool_demo.py
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from butter.core import Risk, ToolResult
from butter.permissions import PermissionEngine, WorkspaceGuard
from butter.session import AuditLogger
from butter.tools import ToolExecutor, ToolRegistry
from butter.tools.base import Tool


class WordCountTool(Tool):
    """Count lines, words, and characters in a workspace file."""

    name = "word_count"
    description = "Count lines, words, and characters in a text file in the workspace."
    description_short = "Count lines, words, and characters in a file."
    risk = Risk.READ
    path_parameters = ("path",)
    max_output_chars = 1000
    parameters = {
        "type": "object",
        "properties": {
            "path": {"type": "string", "description": "Relative file path to count."},
        },
        "required": ["path"],
    }

    def __init__(self, guard: WorkspaceGuard) -> None:
        super().__init__()
        self.guard = guard

    def preview(self, args: dict[str, Any]) -> str:
        return f"word_count({args.get('path', '')!r})"

    def execute(self, args: dict[str, Any], context: Any = None) -> ToolResult:
        target = self.guard.resolve_inside(str(args["path"]))
        if not target.is_file():
            return ToolResult(ok=False, output=f"File not found: {args['path']}")
        text = target.read_text(encoding="utf-8", errors="replace")
        lines = len(text.splitlines())
        words = len(text.split())
        return ToolResult(
            ok=True,
            output=f"{args['path']}: {lines} lines, {words} words, {len(text)} chars",
        )


def main() -> int:
    workspace = Path.cwd()
    guard = WorkspaceGuard(workspace)
    registry = ToolRegistry()
    registry.register(WordCountTool(guard=guard))
    executor = ToolExecutor(
        registry=registry,
        policy=PermissionEngine(mode="ask"),
        guard=guard,
        audit_logger=AuditLogger(workspace_root=workspace),
    )
    print("Exposed to the model:", [tool.name for tool in registry.for_model(offline=False)])
    result = executor.run("word_count", {"path": "README.md"})
    print("ok:", result.ok)
    print("output:", result.output)
    return 0 if result.ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
