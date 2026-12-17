"""Validation suite execution runner.

Per Part 5 Section 2:
Executes validation tasks against an Agent instance (either fake or live hardware),
measures timings and turns, evaluates pass/fail criteria, and formats results.
"""

from __future__ import annotations

import shutil
import tempfile
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

from butter.agent.loop import Agent
from butter.core import ToolCall, ToolResult
from tests.validation.tasks import VALIDATION_TASKS, TaskEvaluation, ValidationTask


@dataclass
class TaskRunResult:
    """Detailed result of running one validation task."""

    task_id: int
    task_name: str
    prompt: str
    passed: bool
    score: float
    wall_time_s: float
    turns: int
    tool_calls_count: int
    details: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    output_preview: str = ""
    output_text: str = ""
    finish_reason: str = "done"
    provider_finish_reason: str | None = None


class ValidationRunner:
    """Runner for the Butter validation suite."""

    def __init__(self, agent_factory: Callable[..., Agent], fixture_dir: Path):
        self.agent_factory = agent_factory
        self.fixture_dir = fixture_dir

    def run_task(self, task: ValidationTask, verbose: bool = False) -> TaskRunResult:
        with tempfile.TemporaryDirectory(prefix="butter-validation-") as tmp_dir:
            workspace = Path(tmp_dir) / "workspace"
            shutil.copytree(
                self.fixture_dir,
                workspace,
                ignore=shutil.ignore_patterns("__pycache__", ".pytest_cache", ".butter"),
            )
            try:
                agent = self.agent_factory(workspace, task)
            except TypeError:
                agent = self.agent_factory(workspace)

            executed_tool_calls: list[ToolCall] = []

            def on_tool(call: ToolCall, res: ToolResult) -> None:
                executed_tool_calls.append(call)
                if verbose:
                    print(
                        f"  [tool] {call.name}({call.arguments})"
                        f" -> ok={res.ok} ({len(res.output)} chars)"
                    )

            start_time = time.perf_counter()
            agent_result = agent.run(
                user_prompt=task.prompt,
                reset=True,
                on_tool_activity=on_tool,
            )
            elapsed_s = time.perf_counter() - start_time

            if task.evaluate_workspace is not None:
                evaluation: TaskEvaluation = task.evaluate_workspace(
                    agent_result,
                    executed_tool_calls,
                    Path(agent.workspace_root),
                    self.fixture_dir,
                )
            elif task.evaluate is not None:
                evaluation = task.evaluate(agent_result, executed_tool_calls)
            else:
                raise ValueError(f"Task {task.id} has no evaluator")

            preview = agent_result.text.strip().replace("\n", " ")
            if len(preview) > 80:
                preview = preview[:77] + "..."

            return TaskRunResult(
                task_id=task.id,
                task_name=task.name,
                prompt=task.prompt,
                passed=evaluation.passed,
                score=evaluation.score,
                wall_time_s=elapsed_s,
                turns=agent_result.turns,
                tool_calls_count=len(executed_tool_calls),
                details=evaluation.details,
                errors=evaluation.errors,
                output_preview=preview,
                output_text=agent_result.text,
                finish_reason=agent_result.finish_reason,
                provider_finish_reason=agent_result.provider_finish_reason,
            )

    def run_all(
        self,
        task_ids: list[int] | None = None,
        verbose: bool = False,
    ) -> list[TaskRunResult]:
        tasks = [t for t in VALIDATION_TASKS if task_ids is None or t.id in task_ids]
        results: list[TaskRunResult] = []
        for task in tasks:
            if verbose:
                print(f"\n--- Running Task {task.id}: {task.name} ---")
            res = self.run_task(task, verbose=verbose)
            if verbose:
                status = "PASS" if res.passed else "FAIL"
                print(f"Result: {status} (score {res.score:.1f})")
                print(f"Finish: {res.finish_reason}")
                print(f"Provider finish: {res.provider_finish_reason}")
                print(
                    f"Turns: {res.turns}, Tool calls: {res.tool_calls_count}, "
                    f"Time: {res.wall_time_s:.2f}s"
                )
                print(f"Final text: {res.output_preview}")
                if not res.passed:
                    print(f"Errors: {res.errors}")
                    print(f"Failure transcript:\n{res.output_text}")
            results.append(res)
        return results

    @staticmethod
    def format_results_table(results: list[TaskRunResult]) -> str:
        lines = [
            "| # | Task | Status | Score | Turns | Calls | Time (s) | Notes |",
            "| :--- | :--- | :--- | :--- | :--- | :--- | :--- | :--- |",
        ]
        total_score = 0.0
        total_time = 0.0
        total_turns = 0

        for r in results:
            status = "PASS" if r.passed else ("PARTIAL" if r.score > 0 else "FAIL")
            notes = r.details[0] if r.details else (r.errors[0] if r.errors else "")
            if len(notes) > 40:
                notes = notes[:37] + "..."
            lines.append(
                f"| {r.task_id} | {r.task_name} | {status} | {r.score:.1f} | "
                f"{r.turns} | {r.tool_calls_count} | {r.wall_time_s:.2f}s | {notes} |"
            )
            total_score += r.score
            total_time += r.wall_time_s
            total_turns += r.turns

        lines.append("")
        lines.append(
            f"Total Score: {total_score:.1f}/{len(results)} "
            f"({total_time:.2f}s wall time, {total_turns} total turns)"
        )
        return "\n".join(lines)
