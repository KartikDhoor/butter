"""Unified and side-by-side diff rendering for Rich consoles (Session 5.5)."""

from __future__ import annotations

import difflib

from rich.table import Table
from rich.text import Text

SIDE_BY_SIDE_MIN_WIDTH = 120


def _render_unified_lines(lines: list[str]) -> Text:
    """Colorize unified diff lines as a Rich Text object."""
    out = Text()
    for idx, line in enumerate(lines):
        if idx > 0:
            out.append("\n")
        if line.startswith(("---", "+++")):
            out.append(line, style="bold")
        elif line.startswith("@@"):
            out.append(line, style="cyan")
        elif line.startswith("+"):
            out.append(line, style="green")
        elif line.startswith("-"):
            out.append(line, style="red")
        else:
            out.append(line)
    return out


def render_diff(
    old_text: str,
    new_text: str,
    path: str = "file",
    width: int = 80,
) -> Table | Text:
    """Render a diff as unified (<120 cols) or side-by-side (>=120 cols)."""
    old_lines = old_text.splitlines()
    new_lines = new_text.splitlines()

    if width < SIDE_BY_SIDE_MIN_WIDTH:
        diff_lines = list(
            difflib.unified_diff(
                old_lines,
                new_lines,
                fromfile=f"a/{path}",
                tofile=f"b/{path}",
                lineterm="",
            )
        )
        if not diff_lines:
            return Text(f"(no changes in {path})", style="dim")
        return _render_unified_lines(diff_lines)

    table = Table(
        title=f"Diff: {path}",
        show_header=True,
        header_style="bold",
        expand=True,
        box=None,
    )
    table.add_column("Before", ratio=1, overflow="fold")
    table.add_column("After", ratio=1, overflow="fold")

    matcher = difflib.SequenceMatcher(None, old_lines, new_lines)
    has_changes = False
    for tag, i1, i2, j1, j2 in matcher.get_opcodes():
        if tag == "equal":
            for offset in range(i2 - i1):
                ln_old = i1 + offset + 1
                ln_new = j1 + offset + 1
                table.add_row(
                    Text(f"{ln_old:>4}   {old_lines[i1 + offset]}", style="dim"),
                    Text(f"{ln_new:>4}   {new_lines[j1 + offset]}", style="dim"),
                )
        elif tag == "replace":
            has_changes = True
            span = max(i2 - i1, j2 - j1)
            for offset in range(span):
                left = (
                    Text(f"{i1 + offset + 1:>4} - {old_lines[i1 + offset]}", style="red")
                    if i1 + offset < i2
                    else Text("")
                )
                right = (
                    Text(f"{j1 + offset + 1:>4} + {new_lines[j1 + offset]}", style="green")
                    if j1 + offset < j2
                    else Text("")
                )
                table.add_row(left, right)
        elif tag == "delete":
            has_changes = True
            for offset in range(i2 - i1):
                table.add_row(
                    Text(f"{i1 + offset + 1:>4} - {old_lines[i1 + offset]}", style="red"),
                    Text(""),
                )
        elif tag == "insert":
            has_changes = True
            for offset in range(j2 - j1):
                table.add_row(
                    Text(""),
                    Text(f"{j1 + offset + 1:>4} + {new_lines[j1 + offset]}", style="green"),
                )

    if not has_changes:
        return Text(f"(no changes in {path})", style="dim")
    return table


def render_unified_diff_text(diff_text: str, width: int = 80) -> Table | Text:
    """Render an existing unified-diff string as unified (<120) or side-by-side (>=120)."""
    lines = diff_text.splitlines()
    if width < SIDE_BY_SIDE_MIN_WIDTH:
        return _render_unified_lines(lines)

    table = Table(show_header=True, header_style="bold", expand=True, box=None)
    table.add_column("Before", ratio=1, overflow="fold")
    table.add_column("After", ratio=1, overflow="fold")

    pending_del: list[str] = []
    pending_add: list[str] = []

    def _flush_pending() -> None:
        span = max(len(pending_del), len(pending_add))
        for idx in range(span):
            left = (
                Text(f"- {pending_del[idx]}", style="red")
                if idx < len(pending_del)
                else Text("")
            )
            right = (
                Text(f"+ {pending_add[idx]}", style="green")
                if idx < len(pending_add)
                else Text("")
            )
            table.add_row(left, right)
        pending_del.clear()
        pending_add.clear()

    for line in lines:
        if line.startswith(("---", "+++", "@@")):
            _flush_pending()
            continue
        if line.startswith("-"):
            pending_del.append(line[1:])
        elif line.startswith("+"):
            pending_add.append(line[1:])
        else:
            _flush_pending()
            ctx = line[1:] if line.startswith(" ") else line
            table.add_row(Text(f"  {ctx}", style="dim"), Text(f"  {ctx}", style="dim"))

    _flush_pending()
    return table
