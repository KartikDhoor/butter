"""Planner and reviewer cloud calls (Session 8.1).

The planner is another provider role on the existing OpenAI-compatible adapter,
not a new architecture. This module holds the only gateway that sends text to
the planner model, and it accepts only payloads built by the outbound guard.
"""

from __future__ import annotations

import time
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any

from butter.core import Message
from butter.planner.config import PlannerConfig
from butter.planner.outbound import (
    OutboundPayload,
    audit_record,
)
from butter.planner.prompts import PROMPT_VERSION
from butter.providers.base import AuthError, Provider, Usage
from butter.providers.cloud import (
    DEFAULT_LOCAL_OPENAI_BASE_URL,
    default_base_url,
    is_openai_compat_provider,
    requires_api_key,
)
from butter.providers.keys import key_env_var, resolve_api_key
from butter.providers.ollama import OllamaProvider
from butter.providers.openai_compat import OpenAICompatProvider
from butter.session.audit import mask_secrets
from butter.tools.net_guard import blocked_url_reason, build_guarded_transport


def _is_loopback_host(host: str) -> bool:
    """Return True when a URL host is an explicit loopback address."""
    text = host.strip().lower().strip("[]")
    return text in ("localhost", "127.0.0.1", "::1", "[::1]") or text.startswith(
        "127."
    )


def validate_planner_base_url(url: str) -> str:
    """Refuse non-https cloud base URLs and literal private/loopback targets.

    Loopback is allowed only when the user explicitly configured it. All
    connections (including redirects) use the guarded transport, which pins
    every hop to a validated public IP.
    """
    from urllib.parse import urlsplit

    parsed = urlsplit(url.strip())
    host = parsed.hostname or ""
    if parsed.scheme.lower() not in ("https", "http"):
        raise PlannerCallError(
            "Planner base URL must use https (or an explicit loopback http URL)."
        )
    reason = blocked_url_reason(url)
    if reason is not None and not _is_loopback_host(host):
        raise PlannerCallError(f"Planner base URL refused: {reason}")
    if parsed.scheme.lower() == "http" and not _is_loopback_host(host):
        raise PlannerCallError(
            "Planner base URL must use https unless it is an explicit loopback address."
        )
    return url.rstrip("/")


def _guarded_http_client() -> Any:
    """Build an httpx client whose transport refuses private/redirect targets."""
    import httpx

    return httpx.Client(transport=build_guarded_transport(), follow_redirects=False)


class PlannerCallError(RuntimeError):
    """Raised when the planner provider cannot be built or called."""


class BudgetExceededError(PlannerCallError):
    """Raised when a cloud call would exceed configured token or USD caps."""


@dataclass(frozen=True)
class PlannerResponse:
    """One planner call result with the exact payload hash that produced it."""

    text: str
    finish_reason: str
    provider: str
    model: str
    prompt_version: str
    payload_sha256: str
    prompt_tokens: int = 0
    completion_tokens: int = 0
    cached_tokens: int = 0
    wall_ms: int = 0
    estimated_usage: bool = False


def build_planner_provider(
    config: PlannerConfig,
    *,
    api_key: str | None = None,
) -> Provider:
    """Build the planner provider from the planner config and the key chain."""
    name = config.provider.strip().lower()
    if is_openai_compat_provider(name):
        resolved = resolve_api_key(name)
        key = api_key or resolved.api_key
        if requires_api_key(name) and not key:
            raise AuthError(
                f"No API key found for planner provider '{name}'. Set "
                f"{key_env_var(name)}, use the OS keyring under service 'butter', "
                f"or add api_key under [providers.{name}] in ~/.butter/config.toml."
            )
        base_url = validate_planner_base_url(
            config.base_url or default_base_url(name) or DEFAULT_LOCAL_OPENAI_BASE_URL
        )
        return OpenAICompatProvider(
            model=config.model,
            base_url=base_url,
            name=name,
            api_key=key or "ollama",
            temperature=0.1,
            max_output=config.max_plan_tokens,
            short_descriptions=True,
            timeout=120.0,
            stream=False,
            http_client=_guarded_http_client(),
        )
    return OllamaProvider(
        model=config.model,
        base_url="http://localhost:11434",
        temperature=0.1,
        num_ctx=max(8192, config.max_plan_tokens),
        short_descriptions=True,
    )


def planner_needs_key(config: PlannerConfig) -> bool:
    """Return False when the planner provider is local (no key needed)."""
    return requires_api_key(config.provider)


class PlannerGateway:
    """The single path that sends planner text to a provider."""

    def __init__(
        self,
        provider: Provider,
        *,
        provider_name: str,
        model: str,
        audit_logger: Any = None,
        usage_ledger: Any = None,
        session_id: str = "",
        task_id: str = "",
        unit_id: str | None = None,
        extra_secrets: tuple[str, ...] = (),
        verbose_payloads: bool = False,
        clock: Any = time.perf_counter,
        budget_guard: Any = None,
        peak_hours: str = "",
        max_output_tokens: int = 1024,
    ) -> None:
        self.provider = provider
        self.provider_name = provider_name.strip().lower()
        self.model = model
        self.audit_logger = audit_logger
        self.usage_ledger = usage_ledger
        self.session_id = session_id
        self.task_id = task_id
        self.unit_id = unit_id
        self.extra_secrets = extra_secrets
        self.verbose_payloads = verbose_payloads
        self._clock = clock
        self.budget_guard = budget_guard
        self.peak_hours = peak_hours.strip()
        self.max_output_tokens = max(1, int(max_output_tokens))

    def complete(
        self,
        payload: OutboundPayload,
        *,
        prompt_version: str = PROMPT_VERSION,
        stage: str = "plan",
        response_format: dict[str, Any] | None = None,
    ) -> PlannerResponse:
        """Send one guarded payload and log size, hash, and (optionally) masked text."""
        if not isinstance(payload, OutboundPayload):
            raise PlannerCallError(
                "Planner text must be built with build_outbound(); "
                f"got {type(payload).__name__}."
            )
        local_call = not planner_needs_key(
            PlannerConfig(provider=self.provider_name, model=self.model)
        )
        if self.budget_guard is not None:
            decision = self.budget_guard.check_pre_call(
                stage=stage,
                payload_tokens=payload.tokens,
                max_output_tokens=self.max_output_tokens,
                model=self.model,
                local=local_call,
            )
            if not decision.allowed:
                raise BudgetExceededError(decision.reason)
        messages: list[Message] = []
        if payload.system:
            messages.append(Message(role="system", content=payload.system))
        messages.append(Message(role="user", content=payload.user))

        stored_text: str | None = None
        if self.verbose_payloads:
            stored_text = mask_secrets(payload.text, self.extra_secrets)
        if self.audit_logger is not None:
            self.audit_logger.log_event(
                "planner_outbound",
                audit_record(
                    payload,
                    provider=self.provider_name,
                    model=self.model,
                    prompt_version=prompt_version,
                    stored_text=stored_text,
                ),
            )

        started = self._clock()
        chat_kwargs: dict[str, Any] = (
            {"response_format": response_format} if response_format is not None else {}
        )
        response = self.provider.chat(messages, **chat_kwargs)
        wall_ms = int((self._clock() - started) * 1000)
        usage: Usage | None = response.usage
        prompt_tokens = usage.prompt_tokens if usage is not None else 0
        completion_tokens = usage.completion_tokens if usage is not None else 0
        cached_tokens = usage.cached_tokens if usage is not None else 0
        estimated = usage is None
        if estimated:
            prompt_tokens = payload.tokens
            completion_tokens = max(1, len(response.message.content) // 4)

        recorded_cost = 0.0
        if self.usage_ledger is not None:
            recorded = self._record_usage(
                prompt_tokens=prompt_tokens,
                completion_tokens=completion_tokens,
                cached_tokens=cached_tokens,
                wall_ms=wall_ms,
                estimated=estimated,
                stage=stage,
                prompt_version=prompt_version,
            )
            recorded_cost = float(getattr(recorded, "cost_usd", 0.0) or 0.0)
        if self.budget_guard is not None:
            self.budget_guard.record_actual(
                tokens=prompt_tokens + completion_tokens,
                cost_usd=recorded_cost,
                local=local_call,
            )

        finish_reason = str(response.finish_reason or "stop")
        return PlannerResponse(
            text=response.message.content,
            finish_reason=finish_reason,
            provider=self.provider_name,
            model=self.model,
            prompt_version=prompt_version,
            payload_sha256=payload.sha256,
            prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens,
            cached_tokens=cached_tokens,
            wall_ms=wall_ms,
            estimated_usage=estimated,
        )

    def _record_usage(
        self,
        *,
        prompt_tokens: int,
        completion_tokens: int,
        cached_tokens: int,
        wall_ms: int,
        estimated: bool,
        stage: str = "plan",
        prompt_version: str = PROMPT_VERSION,
    ) -> Any:
        """Write one planner usage event to the Phase 7 ledger."""
        from butter.usage.ledger import UsageEvent, in_peak_window

        now_iso = datetime.now(timezone.utc).isoformat()
        actor = "reviewer" if stage == "review" else "planner"
        peak = bool(self.peak_hours and in_peak_window(now_iso, self.peak_hours))
        event = UsageEvent(
            ts=now_iso,
            session=self.session_id,
            task_id=self.task_id,
            unit_id=self.unit_id,
            actor=actor,
            provider=self.provider_name,
            model=self.model,
            input_tokens=prompt_tokens,
            output_tokens=completion_tokens,
            cached_tokens=cached_tokens,
            wall_ms=wall_ms,
            local=not planner_needs_key(
                PlannerConfig(provider=self.provider_name, model=self.model)
            ),
            cost_usd=0.0,
            estimated=estimated,
            stage=stage,
            peak=peak,
            template_version=prompt_version,
        )
        return self.usage_ledger.record(event)
