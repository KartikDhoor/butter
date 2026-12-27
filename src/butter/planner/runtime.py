"""Planner runtime: mode, consent, plan call, validation, approval (Sessions 8.1-8.5).

The runtime is the only object the CLI talks to. It holds the planner config,
owns the outbound guard builds, performs the one repair retry, and saves plans.
It never edits files and never bypasses a permission prompt.
"""

from __future__ import annotations

import re
import sys
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Any, TextIO

from butter.config import PLANNER_MODES
from butter.permissions.guard import WorkspaceGuard
from butter.planner.approval import (
    APPROVAL_TIMEOUT_SECONDS,
    ApprovalResult,
    request_approval,
    revalidate,
    save_plan,
)
from butter.planner.config import (
    PlannerConfig,
    PlannerConfigError,
    planner_config_from,
)
from butter.planner.consent import (
    ConsentError,
    consent_explanation,
    has_consent,
    load_consent,
    revoke_consent,
    save_consent,
)
from butter.planner.outbound import (
    OutboundPayload,
    OutboundPayloadError,
    OutboundSection,
    build_outbound,
    format_payload_preview,
)
from butter.planner.prompts import (
    PROMPT_VERSION,
    build_plan_prompt,
    build_repair_prompt,
)
from butter.planner.provider import (
    PlannerCallError,
    PlannerGateway,
    PlannerResponse,
    build_planner_provider,
    planner_needs_key,
)
from butter.planner.schema import (
    Plan,
    PlanParseError,
    PlanValidationError,
    parse_plan,
    validate_plan,
)
from butter.providers.base import AuthError, Provider, ProviderError
from butter.providers.keys import key_env_var, resolve_api_key

_PATH_RE = re.compile(
    r"[\w./\\-]+\.(?:py|pyi|js|mjs|cjs|ts|tsx|jsx|json|md|toml|ya?ml|html|css|"
    r"scss|go|rs|java|kt|c|h|cpp|hpp|cs|rb|php|sh|ps1|sql|txt|cfg|ini)",
    re.IGNORECASE,
)
TEST_COMMAND = "Reply with the single word: pong."


@dataclass(frozen=True)
class PlanOutcome:
    """Result of one planner attempt for a task."""

    status: str
    plan: Plan | None = None
    message: str = ""
    task_id: str = ""
    json_path: Path | None = None
    md_path: Path | None = None

    @property
    def planned(self) -> bool:
        """Return True when a plan was saved."""
        return self.plan is not None and self.json_path is not None


def extract_task_files(
    task: str, workspace_root: str | Path, guard: WorkspaceGuard | None = None
) -> tuple[str, ...]:
    """Return workspace-relative file paths named in the task text."""
    active_guard = guard or WorkspaceGuard(workspace_root)
    found: list[str] = []
    for match in _PATH_RE.finditer(task):
        raw = match.group(0).replace("\\", "/")
        while raw.startswith("./"):
            raw = raw[2:]
        if not raw or raw.startswith(".."):
            continue
        try:
            resolved = active_guard.resolve_inside(raw)
        except Exception:
            continue
        relpath = resolved.relative_to(active_guard.root).as_posix()
        if relpath and relpath not in found:
            found.append(relpath)
    return tuple(found[:8])


def rules_summary_text(rules_loader: Any, limit: int = 400) -> str:
    """Return a short rules summary for the stable planner prefix."""
    if rules_loader is None:
        return ""
    try:
        _text, report = rules_loader.render()
    except Exception:
        return ""
    lines = [f"- {rule.title}" for rule in getattr(report, "included", ())]
    summary = "\n".join(lines)
    return summary[:limit]


class PlannerRuntime:
    """Mode, consent, plan call, and approval for one session."""

    def __init__(
        self,
        workspace_root: str | Path,
        config: PlannerConfig,
        *,
        audit_logger: Any = None,
        usage_ledger: Any = None,
        rules_loader: Any = None,
        memory_index: Any = None,
        session_id: str = "",
        provider: Provider | None = None,
        provider_factory: Callable[[PlannerConfig], Provider] | None = None,
        guard: WorkspaceGuard | None = None,
        input_fn: Callable[[str], str] | None = None,
        output: TextIO | None = None,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], None] = time.sleep,
        today: Callable[[], date] = date.today,
        verbose_payloads: bool = False,
        extra_secrets: tuple[str, ...] = (),
        max_files_per_unit: int = 1,
        instruction_style: str = "exact_diff",
        max_files: int = 12,
        api_key: str | None = None,
        offline: bool = False,
    ) -> None:
        self.workspace_root = Path(workspace_root).resolve()
        self.config = config
        self.mode = config.mode
        self.audit_logger = audit_logger
        self.usage_ledger = usage_ledger
        self.rules_loader = rules_loader
        self.memory_index = memory_index
        self.session_id = session_id
        self.guard = guard or WorkspaceGuard(self.workspace_root)
        self.input_fn = input_fn or input
        self.output = output if output is not None else sys.stdout
        self.clock = clock
        self.sleep = sleep
        self.today = today
        self.verbose_payloads = verbose_payloads
        self.extra_secrets = extra_secrets
        self.max_files_per_unit = max(1, max_files_per_unit)
        self.instruction_style = instruction_style
        self.max_files = max_files
        self._api_key = api_key
        self.offline = offline
        self._provider = provider
        self._provider_factory = provider_factory
        self._notice: str | None = None
        self._notice_shown = False
        self.last_payload: OutboundPayload | None = None
        self.last_response: PlannerResponse | None = None
        self.last_task: str = ""
        self.current_task_id: str = ""
        self.active_plan: Plan | None = None
        self._plan_seq = 0
        self._consent_error: str | None = None
        try:
            load_consent(self.workspace_root)
        except ConsentError as exc:
            self._consent_error = str(exc)
        if self.mode != "off" and not self._ready():
            self._notice = self._not_ready_reason()
            self.mode = "off"

    # -- status ------------------------------------------------------------

    @property
    def enabled(self) -> bool:
        """Return True when the planner mode is not `off`."""
        return self.mode != "off"

    @property
    def consent_present(self) -> bool:
        """Return True when a consent record covers the planner provider/model."""
        return has_consent(self.workspace_root, self.config.provider, self.config.model)

    def _has_planner_key(self) -> bool:
        """Return True when the planner provider needs no key or has one."""
        if not planner_needs_key(self.config):
            return True
        if self._api_key:
            return True
        try:
            return bool(resolve_api_key(self.config.provider).api_key)
        except Exception:
            return False

    def _ready(self) -> bool:
        """Return True when the planner can be used right now."""
        return (
            not self.offline
            and self.consent_present
            and not self._consent_error
            and self._has_planner_key()
        )

    def _not_ready_reason(self) -> str:
        """Return the one notice for a mode that cannot run."""
        if self.offline:
            return "planner is refused in offline mode"
        if self._consent_error:
            return f"planner {self.mode} needs consent: {self._consent_error}"
        if not self.consent_present:
            return (
                f"planner {self.mode} needs consent for '{self.config.provider}'; "
                "run '/planner consent' first."
            )
        return (
            f"planner {self.mode} needs an API key for '{self.config.provider}'; "
            f"set {key_env_var(self.config.provider)} (mode falls back to off)."
        )

    def take_notice(self) -> str | None:
        """Return the pending notice once, then forget it."""
        if self._notice is None or self._notice_shown:
            return None
        self._notice_shown = True
        return self._notice

    def banner_text(self) -> str:
        """Return the banner segment for the planner state."""
        if self.mode == "off":
            return "planner: off"
        consent = "consented" if self.consent_present else "consent required"
        return f"planner: {self.mode} {self.config.provider} ({consent})"

    def status_text(self) -> str:
        """Return the full `/planner status` report."""
        try:
            consent = load_consent(self.workspace_root)
        except ConsentError:
            consent = None
        if consent is not None:
            consent_line = (
                f"consented ({consent.family}, {consent.granted_on})"
            )
        elif self._consent_error:
            consent_line = f"invalid: {self._consent_error}"
        else:
            consent_line = "not given"
        lines = [
            f"[planner] mode: {self.mode}",
            f"[planner] provider: {self.config.provider} ({self.config.model})",
            f"[planner] consent: {consent_line}",
            f"[planner] approve: {self.config.approve} | review: {self.config.review}",
            f"[planner] caps: plan {self.config.max_plan_tokens} tok, "
            f"task {self.config.max_task_tokens} tok",
            f"[planner] prompt version: {PROMPT_VERSION}",
        ]
        if self.config.peak_hours:
            from butter.planner.router import is_peak_now, next_off_peak_local

            if is_peak_now(self.config.peak_hours):
                off_peak = next_off_peak_local(self.config.peak_hours)
                if off_peak is not None:
                    lines.append(
                        "[planner] peak pricing active; next off-peak (local): "
                        f"{off_peak.strftime('%Y-%m-%d %H:%M %Z')}"
                    )
        if self._notice:
            lines.append(f"[planner] note: {self._notice}")
        return "\n".join(lines)

    # -- mode and consent --------------------------------------------------

    def set_mode(self, raw: str) -> tuple[bool, str]:
        """Switch the planner mode; refuse a non-off mode without consent."""
        value = raw.strip().lower()
        if not value:
            return True, f"[planner] mode: {self.mode}"
        if value not in PLANNER_MODES:
            return False, (
                f"[planner] Unknown planner mode '{value}'. "
                "Use off, auto, or always."
            )
        if value != "off" and not self._ready():
            reason = self._not_ready_reason()
            if self.offline:
                return False, (
                    "[planner] Offline mode refuses planner use; "
                    f"mode stays '{self.mode}'."
                )
            return False, consent_explanation(self.config.provider, self.config.model) + (
                f"\n[planner] Mode stays '{self.mode}'. {reason}"
            )
        self.mode = value
        if self.audit_logger is not None:
            self.audit_logger.log_event(
                "planner_mode",
                {
                    "mode": value,
                    "provider": self.config.provider,
                    "model": self.config.model,
                },
            )
        if value == "auto":
            return True, (
                "[planner] Mode set to 'auto'. Routing lands in Session 8.12; "
                "until then no task is routed and the worker runs solo."
            )
        if value == "off":
            return True, "[planner] Mode set to 'off' (Phase 7 path, no cloud calls)."
        return True, (
            f"[planner] Mode set to 'always' ({self.config.provider}). "
            "A plan is shown for approval before any change."
        )

    def grant_consent(self) -> str:
        """Show exactly what is sent, then record consent for this project."""
        explanation = consent_explanation(self.config.provider, self.config.model)
        deadline = self.clock() + APPROVAL_TIMEOUT_SECONDS
        try:
            answer = self.input_fn(
                f"Send this text to '{self.config.provider}'? [y/N]: "
            ).strip().lower()
        except (KeyboardInterrupt, EOFError):
            answer = "n"
        if self.clock() > deadline:
            return explanation + "\n[planner] Consent not recorded (answered too late)."
        if answer not in ("y", "yes"):
            return explanation + "\n[planner] Consent not recorded."
        record = save_consent(
            self.workspace_root,
            self.config.provider,
            self.config.model,
            today=self.today(),
        )
        self._consent_error = None
        if self.audit_logger is not None:
            self.audit_logger.log_event(
                "planner_consent",
                {
                    "provider": record.provider,
                    "model": record.model,
                    "family": record.family,
                    "granted_on": record.granted_on,
                },
            )
        return (
            explanation
            + f"\n[planner] Consent recorded for {record.provider} "
            f"({record.family}) on {record.granted_on}. "
            "Switch modes with '/mode planner always'."
        )

    def revoke(self) -> str:
        """Delete consent and return the mode to `off`."""
        removed = revoke_consent(self.workspace_root)
        self.mode = "off"
        if self.audit_logger is not None:
            self.audit_logger.log_event(
                "planner_revoke", {"provider": self.config.provider}
            )
        if removed:
            return "[planner] Consent deleted; mode is off."
        return "[planner] No consent file existed; mode is off."

    # -- provider and payloads --------------------------------------------

    def _get_provider(self) -> Provider:
        """Return the planner provider, building it on first use."""
        if self._provider is not None:
            return self._provider
        try:
            if self._provider_factory is not None:
                self._provider = self._provider_factory(self.config)
            else:
                self._provider = build_planner_provider(
                    self.config, api_key=self._api_key
                )
        except AuthError as exc:
            raise PlannerCallError(str(exc)) from exc
        return self._provider

    def _gateway(self) -> PlannerGateway:
        """Return a gateway bound to this session's audit and usage sinks."""
        return PlannerGateway(
            self._get_provider(),
            provider_name=self.config.provider,
            model=self.config.model,
            audit_logger=self.audit_logger,
            usage_ledger=self.usage_ledger,
            session_id=self.session_id,
            task_id=self.current_task_id,
            extra_secrets=self.extra_secrets,
            verbose_payloads=self.verbose_payloads,
            clock=self.clock,
            peak_hours=self.config.peak_hours,
            max_output_tokens=self.config.max_plan_tokens,
        )

    def _recalled_facts(self, task: str) -> tuple[Any, ...]:
        """Recall non-private facts for the prompt (private facts are filtered)."""
        if self.memory_index is None:
            return ()
        try:
            hits = self.memory_index.search(task, limit=8)
        except Exception:
            return ()
        return tuple(
            hit
            for hit in hits
            if not any(str(tag).lower() == "private" for tag in hit.tags)
        )

    def build_plan_payload(
        self,
        task: str,
        files: Sequence[str] = (),
        *,
        include_outlines: bool = True,
    ) -> OutboundPayload:
        """Build the guarded plan payload for `task` (the unit of send)."""
        prompt = build_plan_prompt(
            self.workspace_root,
            task,
            files,
            rules_summary=rules_summary_text(self.rules_loader),
            facts=self._recalled_facts(task),
            max_files_per_unit=self.max_files_per_unit,
            instruction_style=self.instruction_style,
            include_outlines=include_outlines,
        )
        return build_outbound(
            self.workspace_root,
            "plan",
            prompt.system,
            prompt.sections,
            max_tokens=self.config.max_plan_tokens,
            extra_secrets=self.extra_secrets,
            trim_order=("outlines", "facts"),
        )

    def preview_text(self, task: str = "", files: Sequence[str] = ()) -> str:
        """Return the preview of the exact payload the next plan call would send."""
        text = task.strip() or self.last_task
        if not text:
            return (
                "[planner] No task to preview yet. Use '/planner preview <task>' "
                "or start a task in planner mode."
            )
        payload = self.build_plan_payload(text, files)
        return format_payload_preview(
            payload, provider=self.config.provider, model=self.config.model
        )

    def test_call(self) -> tuple[bool, str]:
        """Send one tiny guarded payload, probe capabilities, and store profile."""
        if not self._ready():
            return False, self._not_ready_reason() + " Use '/planner consent' first."
        payload = build_outbound(
            self.workspace_root,
            "plan",
            "You are a connectivity test. Answer with one short word.",
            (OutboundSection(name="ping", text=TEST_COMMAND, trim=False),),
            max_tokens=64,
            extra_secrets=self.extra_secrets,
        )
        self.last_payload = payload
        try:
            response = self._gateway().complete(payload)
        except PlannerCallError as exc:
            return False, f"[planner] Test failed: {exc}"
        except ProviderError as exc:
            return False, f"[planner] Test failed: {exc}"
        echo = " ".join(response.text.split())[:120]
        self.last_response = response

        from datetime import date

        from butter.planner.capability import (
            ProviderCapabilities,
            format_capability_table,
            load_all_capabilities,
            save_capabilities,
        )

        caps = ProviderCapabilities(
            provider=self.config.provider,
            model=self.config.model,
            accepts_model_id=True,
            json_object_mode=False,
            json_word_satisfied=True,
            max_tokens_respected=response.completion_tokens <= 64,
            usage_fields_present=not response.estimated_usage,
            cache_hit_field_present=response.cached_tokens > 0,
            reasoning_default="forced" if "<think>" in response.text.lower() else "off",
            last_verified=date.today().isoformat(),
        )
        save_capabilities(caps)
        table = format_capability_table(load_all_capabilities())
        return True, (
            f"[planner] Test ok: {response.provider}/{response.model} echoed "
            f"'{echo or '(empty)'}' "
            f"({response.prompt_tokens}+{response.completion_tokens} tok, "
            f"sha {response.payload_sha256[:12]}).\n{table}"
        )

    def startup_model_check(self) -> str | None:
        """Warn if planner mode != off and the configured model id is unknown."""
        if self.mode == "off" or not self._ready():
            return None
        from butter.planner.capability import check_model_id

        ok, suggestions = check_model_id(
            self._get_provider(), configured_model=self.config.model
        )
        if ok:
            return None
        hint = f" Suggested: {', '.join(suggestions)}" if suggestions else ""
        return (
            f"[planner] Configured model '{self.config.model}' was not found on "
            f"'{self.config.provider}'.{hint}"
        )

    # -- plan flow ---------------------------------------------------------

    def _next_task_id(self) -> str:
        """Return a plan task id unique within this session."""
        self._plan_seq += 1
        return f"plan-{time.strftime('%Y%m%d-%H%M%S')}-{self._plan_seq}"

    def _validate(self, response: PlannerResponse) -> Plan:
        """Parse and validate one planner response."""
        data = parse_plan(response.text, response.finish_reason)
        return validate_plan(
            data, self.guard, max_files_per_unit=self.max_files_per_unit
        )

    def plan_task(
        self,
        task: str,
        files: Sequence[str] = (),
        *,
        replan_hint: str = "",
        allow_replan: bool = True,
    ) -> PlanOutcome:
        """Run one plan call, one repair retry, then approval and save."""
        self.last_task = task.strip()
        if self.mode == "off":
            return PlanOutcome("not-planned", message="")
        if self.mode == "auto":
            return PlanOutcome(
                "not-planned",
                message=(
                    "[planner] Mode 'auto' has no routing yet (Session 8.12); "
                    "the worker runs solo for this task."
                ),
            )
        if not self._ready():
            return PlanOutcome("failed", message=self._not_ready_reason())

        named = tuple(files) or extract_task_files(task, self.workspace_root, self.guard)
        payload = self.build_plan_payload(task, named)
        self.last_payload = payload
        self.current_task_id = self._next_task_id()
        self._write_preview_notice(payload)
        plan: Plan | None
        try:
            gateway = self._gateway()
            response = gateway.complete(payload)
            self.last_response = response
            plan = self._validate(response)
        except (PlannerCallError, ProviderError, TimeoutError) as exc:
            return self._failed(f"Planner call failed: {exc}")
        except (PlanParseError, PlanValidationError) as first_error:
            plan = self._repair(task, named, first_error)
            if plan is None:
                return self._failed(
                    f"Planner output was invalid twice ({first_error}); continuing solo."
                )

        if replan_hint:
            plan = self._replan(task, named, replan_hint, plan)
            if plan is None:
                return self._failed("Re-plan failed; continuing solo.")
        if plan is None:
            return self._failed("Planner returned no valid plan; continuing solo.")

        warnings: tuple[str, ...] = (
            ("payload was trimmed",)
            if self.last_payload is not None and self.last_payload.trimmed
            else ()
        )
        result = request_approval(
            plan,
            mode=self.config.approve,
            input_fn=self.input_fn,
            output=self.output,
            provider=self.config.provider,
            model=self.config.model,
            warnings=warnings,
            max_files=self.max_files,
            revalidate_fn=lambda candidate: revalidate(
                candidate, self.guard, max_files_per_unit=self.max_files_per_unit
            ),
            clock=self.clock,
            sleep=self.sleep,
        )
        return self._finish_approval(result, task, allow_replan=allow_replan)

    def _repair(
        self,
        task: str,
        files: Sequence[str],
        error: Exception,
    ) -> Plan | None:
        """Make the single repair retry and return a valid plan or None."""
        errors = (
            error.errors
            if isinstance(error, PlanValidationError)
            else (str(error),)
        )
        previous = self.last_response.text if self.last_response is not None else ""
        prompt = build_repair_prompt(
            previous_plan_text=previous,
            errors=errors,
            rules_summary=rules_summary_text(self.rules_loader),
            max_files_per_unit=self.max_files_per_unit,
            instruction_style=self.instruction_style,
        )
        try:
            payload = build_outbound(
                self.workspace_root,
                "repair",
                prompt.system,
                prompt.sections,
                max_tokens=min(self.config.max_plan_tokens, 800),
                extra_secrets=self.extra_secrets,
            )
            self.last_payload = payload
            response = self._gateway().complete(payload)
            self.last_response = response
            return self._validate(response)
        except (PlannerCallError, ProviderError, PlanParseError, PlanValidationError):
            return None
        except OutboundPayloadError:
            return None

    def _replan(self, task: str, files: Sequence[str], hint: str, old: Plan) -> Plan | None:
        """Ask once for a re-plan with a user hint."""
        combined = f"{task}\n\nRe-plan hint: {hint}\nPrevious plan units: " + ", ".join(
            unit.id for unit in old.units
        )
        payload = self.build_plan_payload(combined, files)
        self.last_payload = payload
        try:
            response = self._gateway().complete(payload)
            self.last_response = response
            return self._validate(response)
        except (PlannerCallError, ProviderError, PlanParseError, PlanValidationError):
            return None

    def _write_preview_notice(self, payload: OutboundPayload) -> None:
        """Show the one-screen send summary when `confirm_send` is on."""
        if not self.config.confirm_send:
            return
        files = ", ".join(payload.files) if payload.files else "(none)"
        self.output.write(
            f"[planner] Sending {payload.kind} payload to {self.config.provider} "
            f"({self.config.model}): files {files}, ~{payload.tokens} tokens, "
            f"sha {payload.sha256[:12]}. Send? [Enter to send]: "
        )
        self.output.flush()
        try:
            self.input_fn("")
        except (KeyboardInterrupt, EOFError):
            self.output.write("\n")

    def _finish_approval(
        self, result: ApprovalResult, task: str, *, allow_replan: bool
    ) -> PlanOutcome:
        """Save an approved or plan-only plan and build the outcome."""
        if result.decision == "replan":
            if not allow_replan:
                return PlanOutcome(
                    "cancelled",
                    message="A second re-plan is not offered; the plan is cancelled.",
                )
            return self.plan_task(
                task,
                replan_hint=result.note or "revise the plan",
                allow_replan=False,
            )
        if result.decision == "cancel":
            return PlanOutcome("cancelled", message="Plan cancelled; nothing was written.")
        json_path, md_path = save_plan(
            self.workspace_root, result.plan, self.current_task_id
        )
        self.active_plan = result.plan
        if self.audit_logger is not None:
            self.audit_logger.log_event(
                "planner_plan",
                {
                    "task_id": self.current_task_id,
                    "decision": result.decision,
                    "units": [unit.id for unit in result.plan.units],
                    "files": list(result.plan.files),
                    "provider": self.config.provider,
                    "model": self.config.model,
                    "prompt_version": PROMPT_VERSION,
                    "plan_path": json_path.as_posix(),
                },
            )
        if result.decision == "plan-only":
            message = (
                f"[planner] Plan saved to {md_path.as_posix()} "
                "(approve = never; the worker was not called)."
            )
            return PlanOutcome(
                "plan-only",
                result.plan,
                message,
                self.current_task_id,
                json_path,
                md_path,
            )
        message = (
            f"[planner] Plan approved and saved to {md_path.as_posix()}. "
            "Unit-by-unit execution lands in Session 8.7; no worker call was made."
        )
        return PlanOutcome(
            "approved",
            result.plan,
            message,
            self.current_task_id,
            json_path,
            md_path,
        )

    def set_worker_tier(
        self, instruction_style: str, max_files_per_unit: int
    ) -> None:
        """Update the worker tier limits used for prompt building and validation."""
        self.instruction_style = instruction_style.strip() or "exact_diff"
        self.max_files_per_unit = max(1, int(max_files_per_unit))

    def _failed(self, message: str) -> PlanOutcome:
        """Return a failed outcome and log it once."""
        if self.audit_logger is not None:
            self.audit_logger.log_event(
                "planner_failure",
                {"task_id": self.current_task_id, "reason": message[:300]},
            )
        return PlanOutcome("failed", message=message)


def planner_runtime_from_config(
    workspace_root: str | Path,
    config: Any,
    **kwargs: Any,
) -> PlannerRuntime | None:
    """Build a runtime from ButterConfig; return None for a bad planner section."""
    try:
        planner_config = planner_config_from(config)
    except (AttributeError, PlannerConfigError):
        return None
    return PlannerRuntime(workspace_root, planner_config, **kwargs)
