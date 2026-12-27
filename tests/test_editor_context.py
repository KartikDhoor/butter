"""Tests for the editor-context bridge (Session 7.19)."""

from __future__ import annotations

import io
import json
from pathlib import Path
from unittest.mock import patch

import pytest

from butter.agent.prompts import estimate_tokens
from butter.cli import handle_editor_command, main
from butter.providers.fake import FakeProvider
from butter.rules import RulesLoader
from butter.ui.editor_context import (
    EDITOR_CONTEXT_RELATIVE,
    MAX_DIAGNOSTICS,
    MAX_OPEN_TABS,
    RULE_NAME,
    SUMMARY_CAP_TOKENS,
    EditorContext,
    EditorContextError,
    EditorDiagnostic,
    apply_editor_context,
    format_editor_summary,
    parse_editor_context,
    read_editor_context,
)


def _write_context(ws: Path, payload: object) -> Path:
    path = ws / EDITOR_CONTEXT_RELATIVE
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload), encoding="utf-8")
    return path


def _sample_payload() -> dict[str, object]:
    return {
        "version": 1,
        "generated_at": "2026-12-27T10:00:00",
        "active_file": "src/app.py",
        "open_tabs": ["src/app.py", "src/util.py", "tests/test_app.py"],
        "diagnostics": [
            {
                "file": "src/app.py",
                "line": 12,
                "message": "undefined name 'foo'",
                "severity": "error",
            }
        ],
    }


def test_parse_editor_context_reads_all_fields() -> None:
    ctx = parse_editor_context(json.dumps(_sample_payload()))
    assert ctx.active_file == "src/app.py"
    assert ctx.open_tabs == ("src/app.py", "src/util.py", "tests/test_app.py")
    assert len(ctx.diagnostics) == 1
    diag = ctx.diagnostics[0]
    assert (diag.file, diag.line, diag.severity) == ("src/app.py", 12, "error")
    assert diag.message == "undefined name 'foo'"
    assert ctx.generated_at == "2026-12-27T10:00:00"
    assert not ctx.is_empty


def test_parse_editor_context_rejects_bad_json_and_shapes() -> None:
    with pytest.raises(EditorContextError):
        parse_editor_context("{not json")
    with pytest.raises(EditorContextError):
        parse_editor_context("[]")
    with pytest.raises(EditorContextError):
        parse_editor_context(json.dumps({"active_file": 5}))
    with pytest.raises(EditorContextError):
        parse_editor_context(json.dumps({"open_tabs": "src/app.py"}))
    with pytest.raises(EditorContextError):
        parse_editor_context(json.dumps({"open_tabs": [1]}))
    with pytest.raises(EditorContextError):
        parse_editor_context(json.dumps({"diagnostics": {}}))
    with pytest.raises(EditorContextError):
        parse_editor_context(json.dumps({"diagnostics": ["bad"]}))
    with pytest.raises(EditorContextError):
        parse_editor_context(
            json.dumps({"diagnostics": [{"file": "a.py", "message": "m", "line": "x"}]})
        )


def test_parse_caps_tabs_diagnostics_and_drops_outside_paths() -> None:
    payload = {
        "active_file": "src/app.py",
        "open_tabs": [
            "src/app.py",
            *[f"src/f{i}.py" for i in range(40)],
            "../outside/secret.py",
            "/etc/passwd",
            "C:/Windows/win.ini",
            "src/app.py",
        ],
        "diagnostics": [
            {"file": "src/app.py", "line": i, "message": f"m{i}", "severity": "warning"}
            for i in range(1, 80)
        ]
        + [{"file": "../outside/x.py", "line": 1, "message": "hidden"}],
    }
    ctx = parse_editor_context(json.dumps(payload))
    assert len(ctx.open_tabs) == MAX_OPEN_TABS
    assert ctx.open_tabs[0] == "src/app.py"
    assert all(".." not in tab and ":" not in tab for tab in ctx.open_tabs)
    assert len(ctx.diagnostics) == MAX_DIAGNOSTICS
    assert all(diag.file == "src/app.py" for diag in ctx.diagnostics)


def test_parse_normalizes_line_severity_and_scrubs_markers() -> None:
    payload = {
        "active_file": "src/app.py",
        "diagnostics": [
            {
                "file": "src\\app.py",
                "line": 0,
                "message": "bad <|im_start|> token\nwith\tspace",
                "severity": "fatal",
            },
            {"file": "src/app.py", "line": 3, "message": "", "severity": "hint"},
        ],
    }
    ctx = parse_editor_context(json.dumps(payload))
    first, second = ctx.diagnostics
    assert first.file == "src/app.py"
    assert first.line == 1
    assert first.severity == "error"
    assert "<|im_start|>" not in first.message
    assert "[token removed]" in first.message
    assert second.severity == "hint"
    assert second.message == "(no message)"


def test_parse_tolerates_empty_context() -> None:
    ctx = parse_editor_context("{}")
    assert ctx.is_empty
    assert ctx.active_file == ""
    assert ctx.open_tabs == ()
    assert ctx.diagnostics == ()


def test_read_editor_context_missing_and_malformed(tmp_path: Path) -> None:
    ctx, warning = read_editor_context(tmp_path)
    assert ctx is None
    assert warning == ""

    path = tmp_path / EDITOR_CONTEXT_RELATIVE
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("{broken", encoding="utf-8")
    ctx, warning = read_editor_context(tmp_path)
    assert ctx is None
    assert "Ignoring malformed .butter/editor-context.json" in warning
    assert "invalid JSON" in warning


def test_format_summary_is_capped_at_200_tokens() -> None:
    diags = tuple(
        EditorDiagnostic(
            file=f"src/module_{i}.py",
            line=i,
            message="unused variable in a very long diagnostic message " * 2,
            severity="warning",
        )
        for i in range(MAX_DIAGNOSTICS)
    )
    ctx = EditorContext(
        active_file="src/app.py",
        open_tabs=tuple(f"src/tab_{i}.py" for i in range(MAX_OPEN_TABS)),
        diagnostics=diags,
    )
    summary = format_editor_summary(ctx)
    assert estimate_tokens(summary) <= SUMMARY_CAP_TOKENS
    assert "Active file: src/app.py" in summary
    assert "Open tabs (20):" in summary
    assert "Diagnostics (50):" in summary
    # Only the first diagnostics fit under the cap.
    assert "src/module_0.py" in summary
    assert "src/module_49.py" not in summary


def test_format_summary_empty_and_active_only() -> None:
    assert format_editor_summary(EditorContext()) == ""
    huge_active = "a" * 5000
    ctx = EditorContext(active_file=huge_active)
    summary = format_editor_summary(ctx)
    assert estimate_tokens(summary) <= SUMMARY_CAP_TOKENS


def test_apply_editor_context_replaces_and_removes_rule(tmp_path: Path) -> None:
    loader = RulesLoader(workspace_root=tmp_path)
    _write_context(tmp_path, _sample_payload())

    summary, warning = apply_editor_context(loader, tmp_path)
    assert warning == ""
    assert "Active file: src/app.py" in summary
    rendered, report = loader.render()
    assert "Active file: src/app.py" in rendered
    names = [rule.name for rule in report.included]
    assert names.count(RULE_NAME) == 1

    # Reload does not duplicate the rule.
    apply_editor_context(loader, tmp_path)
    _, report = loader.render()
    assert [rule.name for rule in report.included].count(RULE_NAME) == 1

    # Removing the file removes the rule (v1.0 behavior).
    (tmp_path / EDITOR_CONTEXT_RELATIVE).unlink()
    summary, warning = apply_editor_context(loader, tmp_path)
    assert summary == ""
    assert warning == ""
    rendered, report = loader.render()
    assert "Active file" not in rendered
    assert RULE_NAME not in [rule.name for rule in report.included]


def test_replace_session_rule_without_loader_replace_support(tmp_path: Path) -> None:
    _write_context(tmp_path, _sample_payload())

    class AddOnly:
        def __init__(self) -> None:
            self.added: list[tuple[str, str | None]] = []

        def add_session_rule(self, text: str, name: str | None = None) -> None:
            self.added.append((text, name))

    add_only = AddOnly()
    summary, _ = apply_editor_context(add_only, tmp_path)
    assert summary
    assert add_only.added and add_only.added[0][1] == RULE_NAME

    # A loader proxy with neither method still returns the summary.
    summary, _ = apply_editor_context(object(), tmp_path)
    assert "Active file: src/app.py" in summary


def test_replace_session_rule_returns_rule_and_removes(tmp_path: Path) -> None:
    loader = RulesLoader(workspace_root=tmp_path)
    rule = loader.replace_session_rule(RULE_NAME, "Editor context")
    assert rule is not None
    assert rule.tokens > 0
    assert loader.replace_session_rule(RULE_NAME, None) is None
    assert loader._session_rules == []
    assert loader.replace_session_rule(RULE_NAME, "   ") is None


def test_handle_editor_command_reloads_file(tmp_path: Path) -> None:
    loader = RulesLoader(workspace_root=tmp_path)
    out = io.StringIO()
    handle_editor_command(loader, tmp_path, output=out)
    assert "No .butter/editor-context.json found" in out.getvalue()

    _write_context(tmp_path, _sample_payload())
    out = io.StringIO()
    handle_editor_command(loader, tmp_path, output=out)
    text = out.getvalue()
    assert "[editor] Loaded context: active=src/app.py, 3 tab(s), 1 diagnostic(s)" in text
    assert "Active file: src/app.py" in text

    # A malformed file prints a warning and keeps the session usable.
    (tmp_path / EDITOR_CONTEXT_RELATIVE).write_text("{oops", encoding="utf-8")
    out = io.StringIO()
    assert handle_editor_command(loader, tmp_path, output=out) is True
    text = out.getvalue()
    assert "Ignoring malformed .butter/editor-context.json" in text
    _, report = loader.render()
    assert RULE_NAME not in [rule.name for rule in report.included]


def test_session_start_injects_editor_context_into_system_prompt(tmp_path: Path) -> None:
    _write_context(tmp_path, _sample_payload())
    provider = FakeProvider(responses=["I see the error in src/app.py."])
    with patch("butter.cli.OllamaProvider", return_value=provider):
        code = main(["--workspace", str(tmp_path), "explain this error"])
    assert code == 0
    assert provider.recorded_calls
    system = provider.recorded_calls[0].messages[0]
    assert system.role == "system"
    assert "Active file: src/app.py" in system.content
    assert "undefined name 'foo'" in system.content


def test_session_start_without_file_matches_v1_behavior(tmp_path: Path) -> None:
    provider = FakeProvider(responses=["No editor context."])
    with patch("butter.cli.OllamaProvider", return_value=provider):
        code = main(["--workspace", str(tmp_path), "hello"])
    assert code == 0
    system = provider.recorded_calls[0].messages[0]
    assert "Active file:" not in system.content
    assert "editor-context.json" not in system.content


def test_session_start_with_malformed_file_warns_and_continues(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    path = tmp_path / EDITOR_CONTEXT_RELATIVE
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("not json at all", encoding="utf-8")
    provider = FakeProvider(responses=["Still works."])
    with patch("butter.cli.OllamaProvider", return_value=provider):
        code = main(["--workspace", str(tmp_path), "hello"])
    captured = capsys.readouterr()
    assert code == 0
    assert "Ignoring malformed .butter/editor-context.json" in captured.err
    system = provider.recorded_calls[0].messages[0]
    assert "Active file:" not in system.content
