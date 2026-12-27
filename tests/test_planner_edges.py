"""Coverage-focused edge cases for the planner package (Sessions 8.1-8.5)."""

from __future__ import annotations

import io
import json
from datetime import date
from pathlib import Path
from typing import Any

import pytest

from butter.config import ButterConfig
from butter.permissions.guard import WorkspaceGuard
from butter.planner.approval import (
    active_warnings,
    drop_unit,
    edit_unit_interactive,
    request_approval,
)
from butter.planner.config import (
    DEFAULT_PLANNER_PROVIDER,
    default_planner_config,
    planner_config_from,
)
from butter.planner.consent import save_consent
from butter.planner.outbound import (
    OutboundPayload,
    OutboundSection,
    build_outbound,
    format_payload_preview,
    load_ignore_patterns,
    matches_ignore,
    normalize_relpath,
)
from butter.planner.prompts import MAX_FACTS, _facts_block, file_outline
from butter.planner.provider import PlannerCallError
from butter.planner.runtime import PlannerRuntime, extract_task_files, rules_summary_text
from butter.planner.schema import (
    Plan,
    PlanUnit,
    _check_path,
    _normalize_relpath,
    _strip_fences,
    parse_plan,
    validate_plan,
)
from butter.providers.base import AuthError
from butter.providers.fake import FakeProvider


def _workspace(root: Path) -> None:
    (root / ".butter").mkdir(parents=True, exist_ok=True)
    (root / "src").mkdir(exist_ok=True)
    (root / "src" / "app.py").write_text(
        "def run(value: str) -> str:\n    return value\n", encoding="utf-8"
    )


def _plan() -> Plan:
    return Plan(
        task="Fix src/app.py",
        context_notes="",
        units=(
            PlanUnit("u1", "code", ("src/app.py",), "Return the input unchanged."),
            PlanUnit(
                "u2", "code", ("src/app.py",), "Add a docstring.", depends_on=("u1",)
            ),
        ),
    )


def test_config_blank_provider_and_default_factory() -> None:
    cfg = planner_config_from(ButterConfig(planner_provider="   "))
    assert cfg.provider == DEFAULT_PLANNER_PROVIDER
    assert default_planner_config().enabled is False


def test_outbound_helpers_blank_and_normalization(tmp_path: Path) -> None:
    _workspace(tmp_path)
    assert normalize_relpath("") == ""
    assert normalize_relpath(".\\src\\.\\app.py") == "src/app.py"
    assert _normalize_relpath("./src/app.py") == "src/app.py"
    assert matches_ignore("src/app.py", ("", "!", "*.py")) is True
    assert matches_ignore("src/app.py", ("", "!")) is False

    empty_user = OutboundPayload(
        kind="plan",
        system="System only.",
        user="",
        files=(),
        tokens=3,
        sha256="0" * 64,
        redactions=0,
        trimmed=False,
        notes=(),
        max_tokens=100,
        ignored=(),
    )
    assert empty_user.text == "System only."

    ignore = tmp_path / ".butter" / "planner-ignore"
    assert load_ignore_patterns(tmp_path) == ()
    ignore.write_text("# comment\n*.env\n", encoding="utf-8")
    assert load_ignore_patterns(tmp_path) == ("*.env",)


def test_outbound_truncation_and_preview_trim_notes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _workspace(tmp_path)
    payload = build_outbound(
        tmp_path,
        "plan",
        "System.",
        (OutboundSection(name="task", text="Short task", trim=False),),
    )
    preview = format_payload_preview(
        payload, provider="deepseek", model="deepseek-chat"
    )
    assert "kind:      plan" in preview

    big = ("def big(): pass\n" * 40) + "tail note\n"
    trimmed = build_outbound(
        tmp_path,
        "plan",
        "System.",
        (
            OutboundSection(name="task", text="Fix src", trim=False),
            OutboundSection(name="outlines", text=big, trim=True),
        ),
        max_tokens=80,
    )
    from dataclasses import replace

    preview2 = format_payload_preview(
        replace(trimmed, notes=("trimmed outlines",)),
        provider="deepseek",
        model="deepseek-chat",
    )
    assert "trimmed:   yes" in preview2
    assert "note:      trimmed outlines" in preview2

    from butter.planner import outbound as outbound_mod

    monkeypatch.setattr(
        outbound_mod.Path,
        "read_text",
        lambda self, *a, **k: (_ for _ in ()).throw(OSError("unreadable")),
    )
    (tmp_path / ".butter" / "planner-ignore").write_text("*.py\n", encoding="utf-8")
    assert load_ignore_patterns(tmp_path) == ()


def test_prompts_facts_and_file_outline_errors(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _workspace(tmp_path)

    class _Fact:
        def __init__(self, text: str, tags: tuple[str, ...] = ()) -> None:
            self.text = text
            self.tags = tags

    facts = [_Fact("PRIVATE", ("private",))] + [
        _Fact(f"public fact {idx}") for idx in range(MAX_FACTS + 3)
    ]
    block = _facts_block(facts)
    assert "PRIVATE" not in block
    assert block.count("\n- ") == MAX_FACTS

    assert file_outline(tmp_path, "../outside.py") == ""
    assert "def run(value: str) -> str:" in file_outline(tmp_path, "src/app.py")

    from butter.planner import prompts as prompts_mod

    monkeypatch.setattr(
        prompts_mod,
        "render_outline_for_file",
        lambda *a, **k: (_ for _ in ()).throw(OSError("outline failed")),
    )
    assert file_outline(tmp_path, "src/app.py") == ""


def test_schema_edge_inputs_and_strip_fences(tmp_path: Path) -> None:
    _workspace(tmp_path)
    assert _strip_fences("```") == "```"
    assert parse_plan('```json\n{"task": "Fix", "units": [{"files": ["src/app.py"]}]}\n```')[
        "task"
    ] == "Fix"

    blocked = PlanUnit(
        "u1", "code", ("src/app.py",), "Do work.", depends_on=("u0",), blocked=True
    )
    assert blocked.to_record()["blocked"] is True
    assert drop_unit(_plan(), "u1").find("u2") is not None  # type: ignore[arg-type]

    guard = WorkspaceGuard(tmp_path)
    raw: dict[str, Any] = {
        "task": "Fix edge cases",
        "units": [
            "not a dict",
            {
                "id": "u1",
                "type": "code",
                "files": [123, "./", "src/app.py"],
                "description": None,
                "depends_on": ["", "u1", "u1"],
            },
        ],
    }
    with pytest.raises(Exception) as exc:
        validate_plan(raw, guard)
    message = "; ".join(getattr(exc.value, "errors", [str(exc.value)]))
    assert "unit 1 is not an object" in message
    assert "non-string file entry" in message
    assert "empty file path" in message
    assert "unit 2 has no description" in message
    assert "empty dependency" in message

    errors: list[str] = []
    monkeypatch_path = Path("/outside")
    _check_path("src/app.py", _FakeGuard(tmp_path, monkeypatch_path), 1, errors)  # type: ignore[arg-type]
    assert "outside the workspace" in errors[0]


class _FakeGuard:
    def __init__(self, root: Path, resolved: Path) -> None:
        self.root = root
        self._resolved = resolved

    def resolve_inside(self, _relpath: str) -> Path:
        return self._resolved


def test_approval_interactive_editor_and_rejections(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    plan = _plan()
    with pytest.raises(KeyError, match="Unknown unit id"):
        edit_unit_interactive(plan, "missing", inline="new")

    def _interrupt(_prompt: str) -> str:
        raise KeyboardInterrupt

    with pytest.raises(ValueError, match="Empty description"):
        edit_unit_interactive(plan, "u1", input_fn=_interrupt, editor="")

    edited = edit_unit_interactive(
        plan, "u1", editor="my-editor --flag", run_fn=lambda _argv: None
    )
    assert edited.find("u1") is not None

    def _fake_editor(argv: list[str], **_kwargs: Any) -> None:
        Path(argv[-1]).write_text("Edited via subprocess.", encoding="utf-8")

    monkeypatch.setattr("butter.planner.approval.subprocess.run", _fake_editor)
    edited2 = edit_unit_interactive(plan, "u1", editor="my-editor")
    assert edited2.find("u1").description == "Edited via subprocess."

    monkeypatch.setattr(
        "butter.planner.approval.os.unlink",
        lambda _p: (_ for _ in ()).throw(OSError("busy")),
    )
    edited3 = edit_unit_interactive(plan, "u1", editor="my-editor")
    assert edited3.find("u1").description == "Edited via subprocess."

    output = io.StringIO()
    answers = iter(
        [
            "e",
            "nope",
            "e",
            "u1",
            "",
            "e",
            "u1",
            "Malicious description!",
            "d",
            "nope",
            "d",
            "u1",
            "n",
        ]
    )
    result = request_approval(
        plan,
        mode="ask",
        input_fn=lambda _p: next(answers),
        output=output,
        revalidate_fn=lambda candidate: (candidate, ("edit rejected",)),
    )
    assert result.decision == "cancel"
    text = output.getvalue()
    assert "No unit with id 'nope'" in text
    assert "Empty description" in text
    assert "Edit rejected: edit rejected" in text
    assert "Drop rejected: edit rejected" in text

    out2 = io.StringIO()
    blocked_plan = drop_unit(plan, "u1")
    active_warnings(("payload was trimmed",), blocked_plan, max_files=1)
    answers2 = iter(["d", "u1", "n"])
    result2 = request_approval(
        plan,
        mode="ask",
        input_fn=lambda _p: next(answers2),
        output=out2,
        revalidate_fn=lambda candidate: (candidate, ()),
    )
    assert result2.decision == "cancel"
    assert "Blocked dependent unit(s)" in out2.getvalue()

    out3 = io.StringIO()
    result3 = request_approval(
        plan,
        mode="ask",
        input_fn=lambda _p: "e",
        output=out3,
        revalidate_fn=None,
    )
    assert result3.decision == "cancel"
    assert "too many approval attempts" in result3.note
    assert "Editing is not available" in out3.getvalue()


def test_runtime_key_rules_banner_consent_and_provider_edges(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _workspace(tmp_path)
    cfg = ButterConfig(planner_provider="deepseek", planner_model="deepseek-chat")
    save_consent(tmp_path, "deepseek", "deepseek-chat", today=date(2027, 4, 12))
    runtime = PlannerRuntime(
        tmp_path,
        planner_config_from(cfg),
        input_fn=lambda _p: "y",
        api_key="sk-fake-runtime-key-123456789",
        rules_loader=_RulesLoader(),
    )
    assert "Task rule A" in rules_summary_text(_RulesLoader())
    runtime.mode = "always"
    assert "consented" in runtime.banner_text()
    assert runtime._has_planner_key() is True
    assert runtime.grant_consent().endswith("Switch modes with '/mode planner always'.")

    ollama = PlannerRuntime(
        tmp_path,
        planner_config_from(ButterConfig(planner_provider="ollama", planner_model="qwen")),
    )
    assert ollama._has_planner_key() is True

    monkeypatch.delenv("DEEPSEEK_API_KEY", raising=False)
    no_key = PlannerRuntime(
        tmp_path,
        planner_config_from(cfg),
        api_key="",
    )
    assert no_key._has_planner_key() is False
    assert no_key._not_ready_reason().startswith("planner off needs an API key")
    no_key.mode = "always"
    assert no_key.plan_task("Fix src/app.py").status == "failed"

    class _AuthProviderFactory:
        def __call__(self, _cfg: Any) -> Any:
            raise AuthError("invalid key")

    bad_provider = PlannerRuntime(
        tmp_path,
        planner_config_from(cfg),
        provider_factory=_AuthProviderFactory(),
        api_key="sk-fake-runtime-key-123456789",
    )
    assert bad_provider.test_call()[0] is False
    with pytest.raises(PlannerCallError, match="invalid key"):
        bad_provider._get_provider()

    built = PlannerRuntime(
        tmp_path,
        planner_config_from(cfg),
        api_key="sk-fake-runtime-key-123456789",
    )
    assert built._get_provider().name == "deepseek"

    class _BadGuard(WorkspaceGuard):
        def resolve_inside(self, relpath: str) -> Path:
            raise RuntimeError("bad path")

    assert extract_task_files("src/app.py", tmp_path, _BadGuard(tmp_path)) == ()


class _RulesLoader:
    def render(self) -> tuple[str, Any]:
        class _Report:
            included = [type("Rule", (), {"title": "Task rule A"})()]

        return "", _Report()


def test_plan_outcome_planned_property(tmp_path: Path) -> None:
    _workspace(tmp_path)
    okay = json.dumps(
        {
            "task": "Fix src/app.py",
            "units": [
                {
                    "id": "u1",
                    "type": "code",
                    "files": ["src/app.py"],
                    "description": "Return value unchanged.",
                    "depends_on": [],
                }
            ],
        }
    )
    save_consent(tmp_path, "deepseek", "deepseek-chat", today=date(2027, 4, 12))
    runtime = PlannerRuntime(
        tmp_path,
        planner_config_from(
            ButterConfig(planner_provider="deepseek", planner_model="deepseek-chat")
        ),
        provider=FakeProvider([okay]),
        input_fn=lambda _p: "a",
        output=io.StringIO(),
        api_key="sk-fake-runtime-key-123456789",
    )
    runtime.mode = "always"
    outcome = runtime.plan_task("Fix src/app.py")
    assert outcome.status == "approved"
    assert outcome.planned is True
    assert runtime.active_plan is not None
