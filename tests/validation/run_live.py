"""Command-line runner for live model validation tasks 1 to 4 on fixture repo.

Per Part 5 Section 2:
Executes the automated validation suite against a live local model (e.g. qwen2.5-coder:3b)
and outputs benchmark timings, turns, and scores.
"""

from __future__ import annotations

import argparse
from pathlib import Path

from butter.agent.loop import Agent, AgentConfig
from butter.permissions.guard import WorkspaceGuard
from butter.permissions.policy import PermissionPolicy
from butter.providers.ollama import OllamaProvider
from butter.tools.executor import ToolExecutor
from butter.tools.read_tools import create_default_registry
from tests.fixtures.generate_sample_repo import populate_fixture_repo
from tests.validation.runner import ValidationRunner
from tests.validation.tasks import ValidationTask


def run_live_validation(
    model: str = "qwen2.5-coder:3b",
    host: str = "http://localhost:11434",
    task_ids: list[int] | None = None,
    fixture_dir: Path | None = None,
) -> None:
    if fixture_dir is None:
        fixture_dir = Path(__file__).resolve().parent.parent / "fixtures" / "sample_repo"

    # Ensure fixture repository is populated
    if not (fixture_dir / "README.md").exists():
        populate_fixture_repo(fixture_dir)

    print("=== Butter Validation Suite (Tasks 1-4) ===")
    print(f"Model: {model} | Host: {host} | Fixture: {fixture_dir.as_posix()}\n")

    def make_live_agent(root: Path, task: ValidationTask | None = None) -> Agent:
        guard = WorkspaceGuard(root)
        registry = create_default_registry(guard=guard)
        policy = PermissionPolicy()
        executor = ToolExecutor(registry=registry, policy=policy, guard=guard)
        provider = OllamaProvider(model=model, base_url=host)
        # 8 turns max per task
        config = AgentConfig(max_turns=8)
        return Agent(provider=provider, executor=executor, config=config, workspace_root=root)

    runner = ValidationRunner(agent_factory=make_live_agent, fixture_dir=fixture_dir)
    results = runner.run_all(task_ids=task_ids, verbose=True)

    print("\n" + runner.format_results_table(results))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Run Butter live validation suite.")
    parser.add_argument("--model", default="qwen2.5-coder:3b", help="Model name.")
    parser.add_argument("--host", default="http://localhost:11434", help="Ollama host.")
    parser.add_argument("--tasks", help="Comma-separated task IDs (e.g. '1,2,3,4').")
    args = parser.parse_args()

    selected_tasks = (
        [int(t.strip()) for t in args.tasks.split(",") if t.strip()]
        if args.tasks
        else [1, 2, 3, 4]
    )

    run_live_validation(model=args.model, host=args.host, task_ids=selected_tasks)

