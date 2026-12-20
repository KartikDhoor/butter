"""Command-line runner for live model validation tasks 1-10 and W1-W3.

Per Part 5 Section 2 and Session 4.10:
Executes the automated validation suite against a live local model (e.g.
qwen2.5-coder:7b) and outputs benchmark timings, turns, and scores. Task 7 is
skipped when no keyed search backend (tavily or exa) is configured.
"""

from __future__ import annotations

import argparse
from datetime import date
from pathlib import Path

import httpx

from butter.agent.loop import Agent
from butter.cli import build_agent
from butter.config import ButterConfig, load_config
from butter.providers.cloud import default_base_url
from tests.fixtures.generate_sample_repo import populate_fixture_repo
from tests.validation.runner import ValidationRunner
from tests.validation.tasks import VALIDATION_TASKS, ValidationTask

FASTAPI_PYPI_URL = "https://pypi.org/pypi/fastapi/json"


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
        "=== Butter Validation Suite (Tasks 1-10, W1-W3) ===\n"
        f"Provider: {provider_name} | Model: {model} | Endpoint: {endpoint} | "
        f"Fixture: {fixture_dir.as_posix()}"
    )


def parse_task_ids(raw: str) -> list[int | str]:
    """Parse comma-separated task ids (ints and W1-W3), rejecting unknown ids."""
    known = {task.id for task in VALIDATION_TASKS}
    known_display = ", ".join(str(task.id) for task in VALIDATION_TASKS)
    selected: list[int | str] = []
    for part in raw.split(","):
        token = part.strip()
        if not token:
            continue
        upper = token.upper()
        task_id: int | str
        if token.isdigit():
            task_id = int(token)
        elif upper in {"W1", "W2", "W3"}:
            task_id = upper
        else:
            task_id = token
        if task_id not in known:
            raise ValueError(f"Unknown task id '{token}'. Valid task ids: {known_display}")
        if task_id not in selected:
            selected.append(task_id)
    if not selected:
        raise ValueError(f"No task ids given. Valid task ids: {known_display}")
    return selected


def search_available_from_config(config: ButterConfig) -> bool:
    """Return True only when a keyed search backend (tavily or exa) is configured."""
    backend = config.search_backend.strip().lower()
    if backend == "tavily":
        return bool(config.tavily_api_key.strip())
    if backend == "exa":
        return bool(config.exa_api_key.strip())
    return False


def lookup_fastapi_version(
    client: httpx.Client | None = None, timeout: float = 10.0
) -> tuple[str | None, str]:
    """Return (info.version, YYYY-MM-DD) from PyPI metadata; version is None on failure."""
    today = date.today().isoformat()
    owns_client = client is None
    active_client = client or httpx.Client(timeout=timeout, follow_redirects=True)
    try:
        response = active_client.get(
            FASTAPI_PYPI_URL, headers={"Accept": "application/json"}
        )
        response.raise_for_status()
        payload = response.json()
        info = payload.get("info") if isinstance(payload, dict) else None
        version = info.get("version") if isinstance(info, dict) else None
        if isinstance(version, str) and version.strip():
            return version.strip(), today
        return None, today
    except (httpx.HTTPError, ValueError):
        return None, today
    finally:
        if owns_client:
            active_client.close()


def run_live_validation(
    model: str = "qwen2.5-coder:3b",
    host: str = "http://localhost:11434",
    task_ids: list[int | str] | None = None,
    fixture_dir: Path | None = None,
    provider_name: str = "ollama",
    base_url: str | None = None,
    expected_version: str | None = None,
) -> None:
    if fixture_dir is None:
        fixture_dir = Path(__file__).resolve().parent.parent / "fixtures" / "sample_repo"

    # Ensure fixture repository is populated
    if not (fixture_dir / "README.md").exists():
        populate_fixture_repo(fixture_dir)

    loaded_cfg = load_config(workspace_root=fixture_dir.resolve())
    cfg = loaded_cfg.config
    search_available = search_available_from_config(cfg)

    if expected_version is None:
        fastapi_version, version_date = lookup_fastapi_version()
    else:
        fastapi_version, version_date = expected_version, date.today().isoformat()

    print(format_run_header(provider_name, model, host, base_url, fixture_dir))
    print(f"Keyed search backend configured: {'yes' if search_available else 'no'}")
    print(
        f"FastAPI expected version: {fastapi_version or 'unavailable'} "
        f"(looked up {version_date})"
    )
    print()

    def make_live_agent(root: Path, task: ValidationTask | None = None) -> Agent:
        agent = build_agent(
            model=model,
            workspace_path=root,
            provider_name=provider_name,
            base_url=base_url,
            ollama_url=host,
            mode="ask",
            prompt_fn=None,
            search_backend=cfg.search_backend,
            tavily_api_key=cfg.tavily_api_key,
            exa_api_key=cfg.exa_api_key,
        )
        agent.config.max_turns = max(10, task.max_turns if task else 10)
        return agent

    runner = ValidationRunner(
        agent_factory=make_live_agent,
        fixture_dir=fixture_dir,
        search_available=search_available,
        expected_version=fastapi_version,
        log_dir=Path(".butter") / "validation-runs",
    )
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
    parser.add_argument(
        "--tasks",
        help="Comma-separated task IDs (e.g. '1,2,7,W1,W2,W3').",
    )
    args = parser.parse_args()

    if args.tasks:
        try:
            selected_tasks = parse_task_ids(args.tasks)
        except ValueError as exc:
            parser.error(str(exc))
    else:
        selected_tasks = [task.id for task in VALIDATION_TASKS]

    run_live_validation(
        model=args.model,
        host=args.host,
        task_ids=selected_tasks,
        provider_name=args.provider,
        base_url=args.base_url,
    )
