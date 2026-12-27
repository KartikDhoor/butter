"""Tests for Phase 8 Session 8.16: recorded fixtures, fake planner, failure modes."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fake_planner import (  # noqa: E402
    PlannerRecorder,
    PlannerReplayProvider,
    ReplayMismatchError,
    ScriptedFakePlannerProvider,
)

from butter.core import Message  # noqa: E402
from butter.permissions.guard import WorkspaceGuard  # noqa: E402
from butter.planner.config import PlannerConfig  # noqa: E402
from butter.planner.executor import build_unit_worker_prompt  # noqa: E402
from butter.planner.prompts import PROMPT_VERSION  # noqa: E402
from butter.planner.runtime import PlannerRuntime  # noqa: E402
from butter.planner.schema import parse_plan, validate_plan  # noqa: E402
from butter.providers.base import (  # noqa: E402
    AuthError,
    ChatResponse,
    ModelNotFound,
    ProviderError,
    RateLimited,
    Usage,
)

FIXTURE_DIR = Path(__file__).resolve().parent / "fixtures" / "planner"


def test_five_recorded_plans_replay_and_pass_quality_metrics(tmp_path: Path) -> None:
    fixtures = sorted(FIXTURE_DIR.glob("*.json"))
    assert len(fixtures) == 5

    ws = tmp_path / "ws"
    ws.mkdir()
    recorder = PlannerRecorder(tmp_path / "recorded")

    for fx_path in fixtures:
        raw = json.loads(fx_path.read_text(encoding="utf-8"))
        plan_dict = raw["plan"]
        for u in plan_dict["units"]:
            for rel in u["files"]:
                target = ws / rel
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_text("# fixture\n", encoding="utf-8")

        plan = validate_plan(
            plan_dict, WorkspaceGuard(ws), max_files_per_unit=1
        )
        # Quality metrics: coverage, dependency validity, unit count, <60% window, no no-op
        named = set(plan.files)
        assert named
        covered = {f for u in plan.units for f in u.files}
        assert named == covered
        seen_ids = set()
        for u in plan.units:
            assert u.description.strip() != ""  # no-op unit detector
            for dep in u.depends_on:
                assert dep in seen_ids
            seen_ids.add(u.id)
            _, tok = build_unit_worker_prompt(
                ws, u, goal=plan.task, window_tokens=8192
            )
            assert tok < int(8192 * 0.60)

        # Record and replay deterministically
        msgs = [
            Message(role="system", content=f"planner {PROMPT_VERSION}"),
            Message(role="user", content=plan.task),
        ]
        saved = recorder.record(
            raw["name"],
            msgs,
            ChatResponse(
                message=Message(role="assistant", content=json.dumps(plan_dict)),
                finish_reason=raw["finish_reason"],
                usage=Usage(**raw["usage"]),
            ),
        )
        replayer = PlannerReplayProvider(saved)
        replayed = replayer.chat(msgs)
        assert parse_plan(replayed.message.content)["task"] == plan.task

        # Changing the prompt template fails with clear "regenerate fixtures" message
        changed_msgs = [
            Message(role="system", content="planner v-changed"),
            Message(role="user", content=plan.task),
        ]
        with pytest.raises(ReplayMismatchError, match="regenerate fixtures"):
            replayer.chat(changed_msgs)


@pytest.mark.parametrize(
    "error",
    [
        TimeoutError("planner timed out"),
        AuthError("invalid key 401"),
        RateLimited("429 exhausted"),
        ModelNotFound("unknown model"),
        ProviderError("502 bad gateway"),
    ],
)
def test_failure_mode_suite_provider_errors_fall_back_gracefully(
    tmp_path: Path, error: Exception
) -> None:
    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / "a.py").write_text("x = 1\n", encoding="utf-8")
    provider = ScriptedFakePlannerProvider([error])
    rt = PlannerRuntime(
        ws,
        PlannerConfig(mode="always", approve="auto"),
        provider=provider,
        api_key="test-key",
        input_fn=lambda _p: "y",
    )
    rt.grant_consent()
    rt.set_mode("always")
    outcome = rt.plan_task("update a.py", files=["a.py"])
    assert outcome.status == "failed"
    assert outcome.message != ""


def test_failure_mode_suite_bad_json_html_and_deleted_file(tmp_path: Path) -> None:
    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / "a.py").write_text("x = 1\n", encoding="utf-8")

    # 1. Server returns non-JSON HTML twice
    html_provider = ScriptedFakePlannerProvider(
        [
            ChatResponse(
                message=Message(role="assistant", content="<html>502</html>"),
                finish_reason="stop",
            ),
            ChatResponse(
                message=Message(role="assistant", content="<html>502</html>"),
                finish_reason="stop",
            ),
        ]
    )
    rt = PlannerRuntime(
        ws,
        PlannerConfig(mode="always", approve="auto"),
        provider=html_provider,
        api_key="test-key",
        input_fn=lambda _p: "y",
    )
    rt.grant_consent()
    rt.set_mode("always")
    outcome = rt.plan_task("update a.py", files=["a.py"])
    assert outcome.status == "failed"
    assert html_provider.calls == 2

    # 2. Plan references a path escaping the workspace -> rejected cleanly
    bad_path_plan = json.dumps(
        {
            "task": "update ../outside.py",
            "context_notes": "",
            "units": [
                {
                    "id": "u1",
                    "type": "code",
                    "files": ["../outside.py"],
                    "description": "edit ../outside.py",
                    "depends_on": [],
                }
            ],
        }
    )
    del_provider = ScriptedFakePlannerProvider(
        [
            ChatResponse(message=Message(role="assistant", content=bad_path_plan)),
            ChatResponse(message=Message(role="assistant", content=bad_path_plan)),
        ]
    )
    rt2 = PlannerRuntime(
        ws,
        PlannerConfig(mode="always", approve="auto"),
        provider=del_provider,
        api_key="test-key",
        input_fn=lambda _p: "y",
    )
    rt2.grant_consent()
    rt2.set_mode("always")
    outcome2 = rt2.plan_task("update gone.py", files=["gone.py"])
    assert outcome2.status == "failed"


def test_meta_all_12_section_14_3_adversarial_tests_exist() -> None:
    adv_text = (
        Path(__file__).resolve().parent / "test_planner_adversarial.py"
    ).read_text(encoding="utf-8")
    for idx in range(56, 68):
        assert f"#{idx}" in adv_text or f"test_{idx}_" in adv_text
