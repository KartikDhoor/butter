"""Tests for unified and side-by-side diff rendering (Session 5.5)."""

from __future__ import annotations

from rich.console import Console
from rich.table import Table
from rich.text import Text

from butter.ui.diff import render_diff, render_unified_diff_text
from butter.ui.tui import RichRenderer


def test_render_diff_unified_at_80_cols() -> None:
    old_text = "def add(a, b):\n    return a - b\n"
    new_text = "def add(a, b):\n    return a + b\n"
    renderable = render_diff(old_text, new_text, path="math.py", width=80)
    assert isinstance(renderable, Text)

    console = Console(record=True, width=80, force_terminal=True)
    renderer = RichRenderer(console=console)
    renderer.render_diff(old_text, new_text, path="math.py")
    out = console.export_text()
    assert "--- a/math.py" in out
    assert "+++ b/math.py" in out
    assert "-    return a - b" in out
    assert "+    return a + b" in out
    assert "Before" not in out


def test_render_diff_side_by_side_at_160_cols() -> None:
    old_text = "line1\nold_val = 1\nonly_old\nline3\n"
    new_text = "line1\nnew_val = 2\nline3\nonly_new\n"
    renderable = render_diff(old_text, new_text, path="app.py", width=160)
    assert isinstance(renderable, Table)

    console = Console(record=True, width=160, force_terminal=True)
    renderer = RichRenderer(console=console)
    renderer.render_diff(old_text, new_text, path="app.py")
    out = console.export_text()
    assert "Before" in out
    assert "After" in out
    assert "old_val = 1" in out
    assert "new_val = 2" in out
    assert "only_old" in out
    assert "only_new" in out
    assert "--- a/app.py" not in out


def test_render_diff_no_changes() -> None:
    text = "same\n"
    assert isinstance(render_diff(text, text, path="same.py", width=80), Text)
    assert isinstance(render_diff(text, text, path="same.py", width=160), Text)


def test_render_unified_diff_text_by_width() -> None:
    unified = (
        "--- a/foo.py\n"
        "+++ b/foo.py\n"
        "@@ -1,3 +1,3 @@\n"
        " keep\n"
        "-old\n"
        "+new\n"
    )
    narrow = render_unified_diff_text(unified, width=80)
    wide = render_unified_diff_text(unified, width=160)
    assert isinstance(narrow, Text)
    assert isinstance(wide, Table)

    c80 = Console(record=True, width=80, force_terminal=True)
    RichRenderer(console=c80).render_diff_preview(unified, title="Preview")
    out80 = c80.export_text()
    assert "@@ -1,3 +1,3 @@" in out80
    assert "-old" in out80
    assert "+new" in out80

    c160 = Console(record=True, width=160, force_terminal=True)
    RichRenderer(console=c160).render_diff_preview(unified, title="Preview")
    out160 = c160.export_text()
    assert "Before" in out160
    assert "After" in out160
    assert "- old" in out160
    assert "+ new" in out160
