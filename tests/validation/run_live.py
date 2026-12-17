"""Command-line runner for live model validation tasks 1-6 and 8-10 on fixture repo.

Per Part 5 Section 2:
Executes the automated validation suite against a live local model (e.g. qwen2.5-coder:3b)
and outputs benchmark timings, turns, and scores. Web task 7 is excluded.
"""

from __future__ import annotations

import argparse
from pathlib import Path

from butter.agent.loop import Agent
from butter.cli import build_agent
from butter.permissions.engine import NeedsAsk, PromptChoice
from butter.providers.cloud import default_base_url
from tests.fixtures.generate_sample_repo import populate_fixture_repo
from tests.validation.runner import ValidationRunner
from tests.validation.tasks import ValidationTask


def format_run_header(
    provider_name: str,
    model: str,
    host: str,
    base_url: str | None,
    fixture_dir: Path,
) -> str:
    """Return the live-run banner with the effective endpoint for the provider."""
    endpoint = base_url or default_base_url(provider_name) or host
    return (
        "=== Butter Validation Suite (Tasks 1-6, 8-10; web task 7 excluded) ===\n"
        f"Provider: {provider_name} | Model: {model} | Endpoint: {endpoint} | "
        f"Fixture: {fixture_dir.as_posix()}"
    )


def run_live_validation(
    model: str = "qwen2.5-coder:3b",
    host: str = "http://localhost:11434",
    task_ids: list[int] | None = None,
    fixture_dir: Path | None = None,
    provider_name: str = "ollama",
    base_url: str | None = None,
) -> None:
    if fixture_dir is None:
        fixture_dir = Path(__file__).resolve().parent.parent / "fixtures" / "sample_repo"

    # Ensure fixture repository is populated
    if not (fixture_dir / "README.md").exists():
        populate_fixture_repo(fixture_dir)

    print(format_run_header(provider_name, model, host, base_url, fixture_dir))
    print()

    def auto_approve(_ask: NeedsAsk) -> PromptChoice:
        return "y"

    def make_live_agent(root: Path, task: ValidationTask | None = None) -> Agent:
        agent = build_agent(
            model=model,
            workspace_path=root,
            provider_name=provider_name,
            base_url=base_url,
            ollama_url=host,
            mode="ask",
            prompt_fn=auto_approve,
        )
        agent.config.max_turns = max(10, task.max_turns if task else 10)
        return agent

    runner = ValidationRunner(agent_factory=make_live_agent, fixture_dir=fixture_dir)
    results = runner.run_all(task_ids=task_ids, verbose=True)

    print("\n" + runner.format_results_table(results))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Run Butter live validation suite.")
    parser.add_argument("--model", default="qwen2.5-coder:3b", help="Model name.")
    parser.add_argument("--host", default="http://localhost:11434", help="Ollama host.")
    parser.add_argument(
        "--provider",
        default="ollama",
        help="Provider name (ollama, gemini, openai, or another OpenAI-compatible provider).",
    )
    parser.add_argument("--base-url", default=None, help="Optional provider base URL.")
    parser.add_argument("--tasks", help="Comma-separated task IDs (e.g. '1,2,3,4').")
    args = parser.parse_args()

    selected_tasks = (
        [int(t.strip()) for t in args.tasks.split(",") if t.strip()]
        if args.tasks
        else [1, 2, 3, 4, 5, 6, 8, 9, 10]
    )

    run_live_validation(
        model=args.model,
        host=args.host,
        task_ids=selected_tasks,
        provider_name=args.provider,
        base_url=args.base_url,
    )

