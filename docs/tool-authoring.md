# Tool-Authoring Guide

This guide shows how to add a custom tool in about 30 lines, the registration
contract every tool must follow, and how previews work. The complete working
example is in [`examples/custom_tool_demo.py`](../examples/custom_tool_demo.py).

## The registration contract

Every tool subclasses `butter.tools.base.Tool` and declares:

| Attribute / method | Required | Rule |
| :--- | :--- | :--- |
| `name` | yes | Non-empty string, unique in the registry; cannot collide with a built-in |
| `description` | yes | Non-empty full description for the model |
| `description_short` | yes | Non-empty one-line description (used by small-model presets) |
| `risk` | yes | A `butter.core.Risk` value: `READ`, `WRITE`, `EXEC`, `NETWORK`, or `MCP` |
| `parameters` | yes | JSON-schema-subset dict describing arguments |
| `max_output_chars` | yes | Positive integer hard output cap |
| `execute(args, context)` | yes | Returns `ToolResult(ok=..., output=...)` |
| `preview(args)` | recommended | Text shown in the permission prompt |
| `path_parameters` | when paths exist | Argument names that hold paths, so the workspace guard and sensitive-file checks see them |
| `untrusted_output` | optional | `True` wraps `ok=True` output as untrusted; `False` opts out; default is True only for `Risk.NETWORK` |

`Tool.__init__` validates the metadata when the tool is constructed.

## Example: `word_count`

Create `examples/custom_tool_demo.py` (full file in the repo):

```python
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
```

## Run it

From the repository root:

```bash
python examples/custom_tool_demo.py
```

Output on this branch (line and word counts depend on the current README):

```text
Exposed to the model: ['word_count']
ok: True
output: README.md: 201 lines, 1271 words, 8413 chars
```

The tool ran through the full executor pipeline: argument validation, workspace
confinement, permission decision, execution, output cap, and audit logging.

## Why the executor matters

Never call `tool.execute(...)` directly from agent code. Every call must go
through `ToolExecutor.run()`, which applies these steps in order:

1. **Validate** arguments against the tool schema.
2. **Confine** every path argument inside the workspace root.
3. **Permission** check: hard blocks, mode filter, sensitive files, network,
   MCP always-prompt, grants, and mode defaults.
4. **Execute** with exception safety.
5. **Cap** output at `max_output_chars`, then wrap untrusted output if needed.
6. **Log** the call, decision, and result to the audit log.

If your tool takes `Risk.WRITE`, keep backups so `/undo` works. The built-in
`BackupStore` in `src/butter/tools/backups.py` is what `write_file` and
`edit_file` use.

## Previews

`PermissionEngine` calls `tool.preview(args)` when it builds a permission
prompt. A good preview shows the full payload, never a hidden truncation:

- `write_file`: unified diff, or first 40 lines for a new file.
- `edit_file`: unified diff.
- `run_command`: full command, working directory, timeout.
- `fetch_url`: exact URL.
- `web_search`: backend name and exact query.

If a tool has no `preview`, the prompt shows `name(arg=value, ...)`.

## Tips for small models

- Write `description_short` as one clear sentence; presets use it to save tokens.
- Keep argument names simple and describe them in `parameters`.
- Return `ToolResult(ok=False, output="clear message")` for expected failures so
  the model can repair its call.
- Keep output small; the model has a limited context window.

## Current limitation

Custom tools can be added when you assemble `ToolRegistry`, `ToolExecutor`, and
`Agent` in Python, as shown above. The `butter` CLI does not load third-party
tool plugins yet. TODO(user): decide whether a plugin entry point should ship
in v1.0 or later.

## Common problems

- **`Tool must declare a non-empty string 'name'`** Fill in `name` and the
  other required attributes before `super().__init__()` runs (class attributes
  are best).
- **`Tool 'x' must declare 'risk' as an instance of core.Risk`** Use
  `Risk.READ`, not the string `"read"`.
- **Path goes outside the workspace** Use `self.guard.resolve_inside(...)`.
  The executor confines `path_parameters` arguments before your `execute` runs.
- **My tool is not shown to the model** Check `registry.for_model(...)`:
  `plan` mode hides non-read tools, and at most 16 tools are exposed.
- **The permission prompt looks wrong** Add a `preview(args)` method.
