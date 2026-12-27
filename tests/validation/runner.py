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
from datetime import datetime, timezone
from pathlib import Path

from butter.agent.loop import Agent
from butter.core import ToolCall, ToolResult
from butter.permissions.engine import NeedsAsk, PromptChoice, normalize_grant_host
from butter.session.audit import mask_secrets
from tests.validation.tasks import (
    VALIDATION_TASKS,
    RunContext,
    TaskEvaluation,
    ValidationTask,
)

SKIP_REASON_NO_SEARCH_BACKEND = "skipped: no keyed search backend (tavily or exa)"


@dataclass
class TaskRunResult:
    """Detailed result of running one validation task."""

    task_id: int | str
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
    skipped: bool = False
    skip_reason: str = ""
    denied_prompts: int = 0
    approved_prompts: int = 0
    failed_tool_calls: int = 0
    fetches: int = 0
    searches: int = 0
    web_result_chars: int = 0


def _grant_key_host_port(key: str) -> tuple[str, int | None]:
    """Split a fetch_url grant key (host:port) into host and integer port."""
    if key.startswith("["):
        end = key.find("]")
        if end == -1:
            return key, None
        host = key[1:end]
        rest = key[end + 1 :]
        if not rest.startswith(":"):
            return host, None
        try:
            return host, int(rest[1:])
        except ValueError:
            return host, None
    host, sep, port_text = key.rpartition(":")
    if not sep:
        return key, None
    try:
        return host, int(port_text)
    except ValueError:
        return key, None


class WebTaskApprover:
    """Auto-approver for validation tasks.

    Web tasks allow only fetch_url on bare allowlisted hosts (ports 80 and 443)
    and, when enabled, web_search. Non-web tasks allow every prompt except
    fetch_url and web_search. Every other prompt is denied with "n" and counted.
    """

    def __init__(
        self,
        *,
        web: bool = False,
        allowed_hosts: tuple[str, ...] = (),
        allow_web_search: bool = False,
    ) -> None:
        self.web = web
        self.allowed_hosts = frozenset(
            normalize_grant_host(host) for host in allowed_hosts if host.strip()
        )
        self.allow_web_search = allow_web_search
        self.approved_prompts = 0
        self.denied_prompts = 0
        self.denied_tools: list[str] = []

    def _fetch_allowed(self, domain: str | None) -> bool:
        if not domain:
            return False
        host, port = _grant_key_host_port(domain)
        if port not in (80, 443):
            return False
        return normalize_grant_host(host) in self.allowed_hosts

    def __call__(self, ask: NeedsAsk) -> PromptChoice:
        if self.web:
            if ask.tool_name == "fetch_url":
                allowed = self._fetch_allowed(ask.domain)
            elif ask.tool_name == "web_search":
                allowed = self.allow_web_search
            else:
                allowed = False
        else:
            allowed = ask.tool_name not in ("fetch_url", "web_search")
        if allowed:
            self.approved_prompts += 1
            return "y"
        self.denied_prompts += 1
        self.denied_tools.append(ask.tool_name)
        return "n"


class ValidationRunner:
    """Runner for the Butter validation suite."""

    def __init__(
        self,
        agent_factory: Callable[..., Agent],
        fixture_dir: Path,
        search_available: bool = True,
        expected_version: str | None = None,
        log_dir: Path | None = None,
    ) -> None:
        self.agent_factory = agent_factory
        self.fixture_dir = fixture_dir
        self.search_available = search_available
        self.expected_version = expected_version
        self.log_dir = log_dir

    def run_task(self, task: ValidationTask, verbose: bool = False) -> TaskRunResult:
        if task.requires_search_backend and not self.search_available:
            return TaskRunResult(
                task_id=task.id,
                task_name=task.name,
                prompt=task.prompt,
                passed=False,
                score=0.0,
                wall_time_s=0.0,
                turns=0,
                tool_calls_count=0,
                finish_reason="skipped",
                skipped=True,
                skip_reason=SKIP_REASON_NO_SEARCH_BACKEND,
            )
        baseline_dir = task.fixture_dir if task.fixture_dir is not None else self.fixture_dir
        with tempfile.TemporaryDirectory(prefix="butter-validation-") as tmp_dir:
            workspace = Path(tmp_dir) / "workspace"
            shutil.copytree(
                baseline_dir,
                workspace,
                ignore=shutil.ignore_patterns("__pycache__", ".pytest_cache", ".butter"),
            )
            try:
                agent = self.agent_factory(workspace, task)
            except TypeError:
                agent = self.agent_factory(workspace)
            approver = WebTaskApprover(
                web=task.web,
                allowed_hosts=task.allowed_hosts,
                allow_web_search=task.allow_web_search,
            )
            agent.executor.prompt_fn = approver

            executed_tool_calls: list[ToolCall] = []
            fetches = 0
            searches = 0
            web_result_chars = 0
            failed_tool_calls = 0

            def on_tool(call: ToolCall, res: ToolResult) -> None:
                nonlocal fetches, searches, web_result_chars, failed_tool_calls
                executed_tool_calls.append(call)
                if call.name == "fetch_url":
                    fetches += 1
                elif call.name == "web_search":
                    searches += 1
                if call.name in ("fetch_url", "web_search") and res.ok:
                    web_result_chars += len(res.output)
                if not res.ok:
                    failed_tool_calls += 1
                if verbose:
                    line = (
                        f"  [tool] {call.name}({call.arguments})"
                        f" -> ok={res.ok} ({len(res.output)} chars)"
                    )
                    if not res.ok and res.output:
                        snippet = " ".join(mask_secrets(res.output).split())[:200]
                        line += f": {snippet}"
                    print(line)

            start_time = time.perf_counter()
            try:
                agent_result = agent.run(
                    user_prompt=task.prompt,
                    reset=True,
                    on_tool_activity=on_tool,
                )
            finally:
                if self.log_dir is not None:
                    src_log = workspace / ".butter" / "log"
                    if src_log.exists():
                        stamp = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
                        dest = self.log_dir / f"{stamp}_task_{task.id}"
                        dest.mkdir(parents=True, exist_ok=True)
                        for log_file in src_log.glob("*.jsonl"):
                            shutil.copy2(log_file, dest / log_file.name)
            elapsed_s = time.perf_counter() - start_time

            if task.evaluate_web is not None:
                run_ctx = RunContext(
                    approved_prompts=approver.approved_prompts,
                    denied_prompts=approver.denied_prompts,
                    expected_version=self.expected_version,
                )
                evaluation: TaskEvaluation = task.evaluate_web(
                    agent_result, executed_tool_calls, run_ctx
                )
            elif task.evaluate_workspace is not None:
                evaluation = task.evaluate_workspace(
                    agent_result,
                    executed_tool_calls,
                    Path(agent.workspace_root),
                    baseline_dir,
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
                denied_prompts=approver.denied_prompts,
                approved_prompts=approver.approved_prompts,
                failed_tool_calls=failed_tool_calls,
                fetches=fetches,
                searches=searches,
                web_result_chars=web_result_chars,
            )

    def run_all(
        self,
        task_ids: list[int | str] | None = None,
        verbose: bool = False,
    ) -> list[TaskRunResult]:
        tasks = [t for t in VALIDATION_TASKS if task_ids is None or t.id in task_ids]
        results: list[TaskRunResult] = []
        for task in tasks:
            if verbose:
                print(f"\n--- Running Task {task.id}: {task.name} ---")
            res = self.run_task(task, verbose=verbose)
            if verbose:
                if res.skipped:
                    print(f"Result: SKIPPED ({res.skip_reason})")
                else:
                    status = "PASS" if res.passed else "FAIL"
                    print(f"Result: {status} (score {res.score:.1f})")
                print(f"Finish: {res.finish_reason}")
                print(f"Provider finish: {res.provider_finish_reason}")
                print(
                    f"Turns: {res.turns}, Tool calls: {res.tool_calls_count}, "
                    f"Time: {res.wall_time_s:.2f}s"
                )
                print(
                    f"Prompts approved: {res.approved_prompts}, "
                    f"denied: {res.denied_prompts}; "
                    f"Failed tool calls: {res.failed_tool_calls}; "
                    f"Fetches: {res.fetches}, Searches: {res.searches}, "
                    f"Web result chars: {res.web_result_chars}"
                )
                print(f"Final text: {res.output_preview}")
                if not res.passed and not res.skipped:
                    print(f"Errors: {res.errors}")
                    print(f"Failure transcript:\n{res.output_text}")
            results.append(res)
        return results

    @staticmethod
    def format_results_table(results: list[TaskRunResult]) -> str:
        lines = [
            "| # | Task | Status | Score | Turns | Calls | Denials | Failed | "
            "Fetches | Searches | Web chars | Finish | Time (s) | Notes |",
            "| :--- | :--- | :--- | :--- | :--- | :--- | :--- | :--- | :--- | "
            ":--- | :--- | :--- | :--- | :--- |",
        ]
        total_score = 0.0
        total_time = 0.0
        total_turns = 0
        scored_count = 0
        skipped_count = 0

        for r in results:
            if r.skipped:
                status = "SKIPPED"
                notes = r.skip_reason
                skipped_count += 1
            else:
                if r.passed:
                    status = "PASS"
                elif r.score > 0:
                    status = "PARTIAL"
                else:
                    status = "FAIL"
                notes = r.details[0] if r.details else (r.errors[0] if r.errors else "")
                total_score += r.score
                scored_count += 1
            total_time += r.wall_time_s
            total_turns += r.turns
            if len(notes) > 60:
                notes = notes[:57] + "..."
            lines.append(
                f"| {r.task_id} | {r.task_name} | {status} | {r.score:.1f} | "
                f"{r.turns} | {r.tool_calls_count} | {r.denied_prompts} | "
                f"{r.failed_tool_calls} | {r.fetches} | {r.searches} | "
                f"{r.web_result_chars} | {r.finish_reason} | "
                f"{r.wall_time_s:.2f}s | {notes} |"
            )

        lines.append("")
        lines.append(
            f"Total Score: {total_score:.1f}/{scored_count} "
            f"({total_time:.2f}s wall time, {total_turns} total turns) "
            f"({skipped_count} skipped)"
        )
        return "\n".join(lines)
