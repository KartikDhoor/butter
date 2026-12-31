"""`get_file_outline` read tool: a cheap repo map (Session 7.7).

Reading three 200-line files costs about 2,400 tokens of a 3,200-token history
budget. An outline of signatures and line numbers costs about a tenth of that.
The outline is a hint, not truth: extractors miss exotic syntax.
"""

from __future__ import annotations

import ast
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from butter.core import Risk, ToolResult
from butter.permissions import WorkspaceGuard
from butter.tools.base import Tool
from butter.tools.read_tools import _is_binary_file, _resolve_tool_path

OUTLINE_MAX_CHARS = 2000
OUTLINE_MAX_ENTRIES = 120
PY_SUFFIXES = {".py"}
REGEX_SUFFIXES = {".js", ".jsx", ".ts", ".tsx", ".go"}
SUPPORTED_SUFFIXES = PY_SUFFIXES | REGEX_SUFFIXES


@dataclass(frozen=True)
class OutlineEntry:
    """One declaration in a file outline."""

    name: str
    kind: str
    line: int
    end_line: int
    signature: str
    indent: int = 0

    def render(self) -> str:
        """Render one outline line, for example `  def save(path):  (line 12)`."""
        pad = "  " * self.indent
        return f"{pad}{self.signature}  (line {self.line})"


def _format_signature(node: ast.AST) -> tuple[str, int]:
    """Return (signature text, indent depth) for a def/class AST node."""
    indent = 0
    text = ""
    if isinstance(node, ast.ClassDef):
        bases = ", ".join(ast.unparse(base) for base in node.bases)
        suffix = f"({bases})" if bases else ""
        text = f"class {node.name}{suffix}:"
    elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
        prefix = "async def" if isinstance(node, ast.AsyncFunctionDef) else "def"
        args = ast.unparse(node.args) if node.args.args or node.args.vararg else ""
        returns = f" -> {ast.unparse(node.returns)}" if node.returns is not None else ""
        text = f"{prefix} {node.name}({args}){returns}:"
    return text, indent


def _walk_ast(
    body: list[ast.stmt],
    entries: list[OutlineEntry],
    depth: int,
    parent_class: bool,
) -> None:
    """Collect classes, functions, and methods from an AST body."""
    for node in body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            signature, _ = _format_signature(node)
            kind = "class" if isinstance(node, ast.ClassDef) else "function"
            entries.append(
                OutlineEntry(
                    name=node.name,
                    kind=kind,
                    line=node.lineno,
                    end_line=getattr(node, "end_lineno", node.lineno) or node.lineno,
                    signature=signature,
                    indent=depth,
                )
            )
            if isinstance(node, ast.ClassDef):
                _walk_ast(node.body, entries, depth + 1, True)
            elif not parent_class:
                _walk_ast(node.body, entries, depth + 1, False)


def _python_outline(content: str) -> list[OutlineEntry]:
    """Extract a Python outline with `ast`; raises SyntaxError when unparsable."""
    tree = ast.parse(content)
    entries: list[OutlineEntry] = []
    _walk_ast(tree.body, entries, 0, False)
    return entries


_PY_FALLBACK_RE = re.compile(
    r"^(?P<indent>[ \t]*)(?P<async>async[ \t]+)?"
    r"(?P<kind>class|def)[ \t]+(?P<name>[A-Za-z_]\w*)[^\n]*",
)

_JS_TS_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    (
        "class",
        re.compile(
            r"^(?P<indent>[ \t]*)(?:export[ \t]+)?(?:default[ \t]+)?"
            r"(?:abstract[ \t]+)?class[ \t]+(?P<name>[A-Za-z_$][\w$]*)"
        ),
    ),
    (
        "interface",
        re.compile(
            r"^(?P<indent>[ \t]*)(?:export[ \t]+)?(?:default[ \t]+)?interface[ \t]+"
            r"(?P<name>[A-Za-z_$][\w$]*)"
        ),
    ),
    (
        "type",
        re.compile(
            r"^(?P<indent>[ \t]*)(?:export[ \t]+)?type[ \t]+(?P<name>[A-Za-z_$][\w$]*)"
            r"[ \t]*="
        ),
    ),
    (
        "enum",
        re.compile(
            r"^(?P<indent>[ \t]*)(?:export[ \t]+)?(?:const[ \t]+)?enum[ \t]+"
            r"(?P<name>[A-Za-z_$][\w$]*)"
        ),
    ),
    (
        "function",
        re.compile(
            r"^(?P<indent>[ \t]*)(?:export[ \t]+)?(?:default[ \t]+)?"
            r"(?:async[ \t]+)?function[ \t*]+(?P<name>[A-Za-z_$][\w$]*)"
        ),
    ),
    (
        "const",
        re.compile(
            r"^(?P<indent>[ \t]*)(?:export[ \t]+)?(?:const|let|var)[ \t]+"
            r"(?P<name>[A-Za-z_$][\w$]*)[ \t]*(?::[^=]+)?=[ \t]*"
            r"(?:async[ \t]*)?(?:function\b|(?=[^\n]*=>))"
        ),
    ),
    (
        "hook",
        re.compile(
            r"^(?P<indent>[ \t]*)const[ \t]*\[[^\]]+\][ \t]*=[ \t]*"
            r"(?P<name>use[A-Z]\w*)"
        ),
    ),
)

_GO_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    (
        "func",
        re.compile(
            r"^(?P<indent>[ \t]*)func[ \t]+(?:\([^)]*\)[ \t]*)?(?P<name>[A-Za-z_]\w*)"
            r"[ \t]*\("
        ),
    ),
    (
        "type",
        re.compile(
            r"^(?P<indent>[ \t]*)type[ \t]+(?P<name>[A-Za-z_]\w*)[ \t]+"
            r"(?:struct|interface)\b"
        ),
    ),
)


def _regex_outline(content: str, suffix: str) -> list[OutlineEntry]:
    """Extract declarations with regular expressions for non-Python files."""
    patterns = _GO_PATTERNS if suffix == ".go" else _JS_TS_PATTERNS
    entries: list[OutlineEntry] = []
    for index, raw_line in enumerate(content.splitlines(), start=1):
        line = raw_line.rstrip()
        if not line.strip():
            continue
        for kind, pattern in patterns:
            match = pattern.match(line)
            if match is None:
                continue
            indent_text = match.group("indent").replace("\t", "  ")
            indent = len(indent_text) // 2
            name = match.group("name")
            signature = line.strip()
            if len(signature) > 100:
                signature = signature[:97] + "..."
            entries.append(
                OutlineEntry(
                    name=name,
                    kind=kind,
                    line=index,
                    end_line=index,
                    signature=signature,
                    indent=indent,
                )
            )
            break
    return entries


def _fallback_python_outline(content: str) -> list[OutlineEntry]:
    """Extract a Python outline with regex when `ast.parse` fails."""
    entries: list[OutlineEntry] = []
    for index, raw_line in enumerate(content.splitlines(), start=1):
        line = raw_line.rstrip()
        match = _PY_FALLBACK_RE.match(line)
        if match is None:
            continue
        kind = match.group("kind")
        indent_count = len(match.group("indent").replace("\t", "  ")) // 2
        name = match.group("name")
        signature = line.strip()
        if len(signature) > 100:
            signature = signature[:97] + "..."
        entries.append(
            OutlineEntry(
                name=name,
                kind=kind,
                line=index,
                end_line=index,
                signature=signature,
                indent=indent_count,
            )
        )
    return entries


def _filter_symbol(entries: list[OutlineEntry], symbol: str) -> list[OutlineEntry]:
    """Return entries whose name matches `symbol` (exact, then substring)."""
    wanted = symbol.strip().lower()
    if not wanted:
        return entries
    exact = [entry for entry in entries if entry.name.lower() == wanted]
    if exact:
        return exact
    return [entry for entry in entries if wanted in entry.name.lower()]


def _render_outline(
    relpath: str, entries: list[OutlineEntry], total_lines: int, symbol: str
) -> str:
    """Render outline entries under a capped character budget."""
    header = f"Outline of {relpath} ({total_lines} lines, {len(entries)} symbols):"
    if not entries:
        return f"{header}\n(no class, function, or type declarations found)"

    lines: list[str] = [header]
    used = len(header)
    shown = 0
    for entry in entries[:OUTLINE_MAX_ENTRIES]:
        rendered = entry.render()
        addition = len(rendered) + 1
        if used + addition > OUTLINE_MAX_CHARS - 120:
            break
        lines.append(rendered)
        used += addition
        shown += 1

    hidden = len(entries) - shown
    if hidden > 0:
        hint = (
            f"... [{hidden} more symbols; narrow with symbol='name']"
            if not symbol
            else f"... [{hidden} more matching symbols; narrow the symbol filter]"
        )
        lines.append(hint)
    return "\n".join(lines)


def render_outline_for_file(target: Path, relpath: str, symbol: str = "") -> str:
    """Render a capped outline for one supported text file (shared read-only helper)."""
    content = target.read_text(encoding="utf-8", errors="replace")
    suffix = target.suffix.lower()
    if suffix in PY_SUFFIXES:
        try:
            entries = _python_outline(content)
        except SyntaxError:
            entries = _fallback_python_outline(content)
    else:
        entries = _regex_outline(content, suffix)
    filtered = _filter_symbol(entries, symbol)
    return _render_outline(relpath, filtered, len(content.splitlines()), symbol)


class FileOutlineTool(Tool):
    """Return classes, functions, and type declarations with line numbers."""

    name = "get_file_outline"
    description = (
        "Return a compact outline of a source file: class, function, and method "
        "signatures with line numbers. Use it before read_file on a long file. "
        "The outline may be incomplete; read the file for exact text."
    )
    description_short = "List file declarations with line numbers."
    risk = Risk.READ
    path_parameters = ("path",)
    max_output_chars = OUTLINE_MAX_CHARS + 300
    parameters = {
        "type": "object",
        "properties": {
            "path": {
                "type": "string",
                "description": "Relative path of the source file.",
            },
            "symbol": {
                "type": "string",
                "description": "Optional name filter for one symbol or prefix.",
            },
        },
        "required": ["path"],
    }

    def __init__(
        self,
        guard: WorkspaceGuard | None = None,
        root: Path | None = None,
    ) -> None:
        super().__init__()
        self.guard = guard if guard is not None else (WorkspaceGuard(root) if root else None)

    def execute(self, args: dict[str, Any], context: Any = None) -> ToolResult:
        """Return a capped outline for a supported source file."""
        raw_path = str(args.get("path", ""))
        if not raw_path:
            return ToolResult(ok=False, output="Missing required argument 'path'")

        try:
            target = _resolve_tool_path(raw_path, guard=self.guard, context=context)
        except Exception as exc:
            return ToolResult(ok=False, output=f"Path resolution error: {exc}")

        if self.guard is not None:
            try:
                rel_parts = target.resolve().relative_to(self.guard.root).parts
                if rel_parts and rel_parts[0].lower() == ".butter":
                    return ToolResult(
                        ok=False,
                        output=(
                            f"Refused to outline '{raw_path}': '.butter/' is an internal folder."
                        ),
                    )
            except ValueError:
                pass
        elif ".butter" in {p.lower() for p in target.parts}:
            return ToolResult(
                ok=False,
                output=f"Refused to outline '{raw_path}': '.butter/' is an internal folder.",
            )

        if not target.exists():
            return ToolResult(ok=False, output=f"File not found: '{raw_path}'")
        if target.is_dir():
            return ToolResult(
                ok=False, output=f"Path is a directory, not a file: '{raw_path}'"
            )
        if _is_binary_file(target):
            return ToolResult(
                ok=False,
                output=f"Cannot outline binary file '{raw_path}'. Use a text source file.",
            )

        suffix = target.suffix.lower()
        if suffix not in SUPPORTED_SUFFIXES:
            allowed = ", ".join(sorted(SUPPORTED_SUFFIXES))
            return ToolResult(
                ok=False,
                output=(
                    f"Cannot outline '{raw_path}': unsupported file type '{suffix or '(none)'}'. "
                    f"Supported types: {allowed}."
                ),
            )

        symbol = str(args.get("symbol", "") or "")
        relpath = target.as_posix()
        try:
            if self.guard is not None:
                relpath = target.relative_to(self.guard.root).as_posix()
            elif context and isinstance(context, dict) and context.get("root"):
                relpath = target.relative_to(Path(context["root"])).as_posix()
        except ValueError:
            relpath = target.as_posix()

        try:
            output = render_outline_for_file(target, relpath, symbol)
        except OSError as exc:
            return ToolResult(ok=False, output=f"Error reading file '{raw_path}': {exc}")
        return ToolResult(ok=True, output=output[: self.max_output_chars])
