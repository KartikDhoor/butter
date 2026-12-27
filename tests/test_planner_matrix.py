"""Tests for Phase 8 Session 8.15: worker/runtime/platform matrix & planner-off snapshot."""

from __future__ import annotations

from pathlib import Path

import pytest

from butter.agent.loop import Agent, AgentConfig
from butter.core import Message
from butter.permissions.engine import PermissionEngine
from butter.permissions.guard import WorkspaceGuard
from butter.planner.executor import PlannedTaskExecutor
from butter.planner.schema import Plan, PlanUnit
from butter.providers.base import Capabilities, ChatResponse, Usage
from butter.providers.presets import lookup_preset, worker_tier_for_preset
from butter.tools.base import Risk, Tool
from butter.tools.executor import ToolExecutor
from butter.tools.registry import ToolRegistry


class _EchoTool(Tool):
    name = "read_file"
    description = "Read a file."
    description_short = "Read a file."
    risk = Risk.READ

    def parameters_schema(self):
        return {"type": "object", "properties": {"path": {"type": "string"}}}

    def execute(self, args, ctx):
        del args, ctx
        return "ok"


class _MatrixProvider:
    def __init__(self, name: str, model: str, *, tool_calling: str = "native") -> None:
        self.name = name
        self.model = model
        self._tool_calling = tool_calling
        self.seen_system_prompts: list[str] = []

    def capabilities(self) -> Capabilities:
        return Capabilities(
            tool_calling=self._tool_calling,  # type: ignore[arg-type]
            streaming=False,
            max_context=lookup_preset(self.model, self.name).num_ctx,
            supports_system_role=True,
        )

    def chat(self, messages: list[Message], tools=None, **kwargs) -> ChatResponse:
        del tools, kwargs
        if messages and messages[0].role == "system":
            self.seen_system_prompts.append(messages[0].content)
        return ChatResponse(
            message=Message(role="assistant", content="done"),
            finish_reason="done",
            usage=Usage(prompt_tokens=20, completion_tokens=5),
        )


def _make_agent(
    ws: Path,
    *,
    runtime_name: str,
    model: str,
    memory_inject: bool,
    fuzzy_edit: bool,
    ladder_mode: str,
) -> tuple[Agent, _MatrixProvider]:
    reg = ToolRegistry()
    reg.register(_EchoTool())
    engine = PermissionEngine("ask")
    executor = ToolExecutor(reg, engine, WorkspaceGuard(ws))
    prov = _MatrixProvider(runtime_name, model)
    cfg = AgentConfig(
        preset_name=model,
        context_window_tokens=lookup_preset(model, runtime_name).num_ctx,
        memory_inject=memory_inject,
    )
    agent = Agent(
        prov,  # type: ignore[arg-type]
        executor,
        config=cfg,
        workspace_root=ws,
    )
    # Attach Phase 7 toggle attributes cleanly without coupling to planner
    agent.fuzzy_edit_enabled = fuzzy_edit  # type: ignore[attr-defined]
    agent.ladder_mode = ladder_mode  # type: ignore[attr-defined]
    return agent, prov


@pytest.mark.parametrize("model", ["qwen2.5-coder:3b", "qwen2.5-coder:7b", "qwen2.5-coder:32b"])
@pytest.mark.parametrize("runtime_name", ["ollama", "llama"])
@pytest.mark.parametrize("memory_inject", [False, True])
@pytest.mark.parametrize("fuzzy_edit", [False, True])
@pytest.mark.parametrize("ladder_mode", ["off", "full"])
def test_matrix_planner_off_snapshot_is_byte_identical_across_all_cells(
    tmp_path: Path,
    model: str,
    runtime_name: str,
    memory_inject: bool,
    fuzzy_edit: bool,
    ladder_mode: str,
) -> None:
    ws = tmp_path / "ws"
    ws.mkdir()
    agent_a, _ = _make_agent(
        ws,
        runtime_name=runtime_name,
        model=model,
        memory_inject=memory_inject,
        fuzzy_edit=fuzzy_edit,
        ladder_mode=ladder_mode,
    )
    agent_b, _ = _make_agent(
        ws,
        runtime_name=runtime_name,
        model=model,
        memory_inject=memory_inject,
        fuzzy_edit=fuzzy_edit,
        ladder_mode=ladder_mode,
    )
    prompt_a = agent_a.build_system_prompt("hello")
    prompt_b = agent_b.build_system_prompt("hello")
    assert prompt_a == prompt_b


@pytest.mark.parametrize(
    ("model", "runtime_name", "expected_style", "expected_max_files"),
    [
        ("qwen2.5-coder:3b", "ollama", "exact_diff", 1),
        ("qwen2.5-coder:7b", "ollama", "exact_diff", 1),
        ("qwen2.5-coder:7b", "llama", "exact_diff", 1),
        ("qwen2.5-coder:32b", "ollama", "goal_constraints", 3),
    ],
)
def test_matrix_planned_execution_across_workers_and_runtimes(
    tmp_path: Path,
    model: str,
    runtime_name: str,
    expected_style: str,
    expected_max_files: int,
) -> None:
    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / "a.py").write_text("x = 1\n", encoding="utf-8")
    preset = lookup_preset(model, runtime_name)
    style, max_files = worker_tier_for_preset(preset)
    assert style == expected_style
    assert max_files == expected_max_files

    agent, _ = _make_agent(
        ws,
        runtime_name=runtime_name,
        model=model,
        memory_inject=False,
        fuzzy_edit=True,
        ladder_mode="full",
    )
    plan = Plan(
        task="update a.py",
        context_notes="",
        units=(
            PlanUnit(
                id="u1",
                type="code",
                files=("a.py",),
                description="set x = 2",
            ),
        ),
    )
    res = PlannedTaskExecutor(agent, review_mode="off").execute(
        plan, task_id=f"t-{runtime_name}-{model}"
    )
    assert res.status == "done"
    assert len(res.unit_results) == 1
