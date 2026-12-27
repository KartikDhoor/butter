"""Planner configuration view over the layered Butter config (Session 8.1).

The `[planner]` section maps onto flat `planner_*` fields in `ButterConfig`.
`ButterConfig` owns validation; this module gives the planner code one small,
read-only object plus the resolved provider/model pair.
"""

from __future__ import annotations

from dataclasses import dataclass

from butter.config import (
    PLANNER_APPROVE_MODES,
    PLANNER_MODES,
    PLANNER_REVIEW_MODES,
    ButterConfig,
)
from butter.providers.cloud import default_model

DEFAULT_PLANNER_PROVIDER = "deepseek"
DEFAULT_PLANNER_MODEL = "deepseek-chat"


class PlannerConfigError(ValueError):
    """Raised when the planner section holds an unusable value."""


@dataclass(frozen=True)
class PlannerConfig:
    """Validated planner settings used by the planner runtime."""

    provider: str = DEFAULT_PLANNER_PROVIDER
    model: str = DEFAULT_PLANNER_MODEL
    base_url: str = ""
    max_plan_tokens: int = 4000
    max_task_tokens: int = 0
    review: str = "unit"
    mode: str = "off"
    approve: str = "ask"
    confirm_send: bool = True
    review_before_apply: bool = False
    peak_hours: str = "00:30-16:30"
    warn_peak: bool = True

    @property
    def enabled(self) -> bool:
        """Return True when a mode other than `off` is selected."""
        return self.mode != "off"


def resolve_planner_model(provider: str, model: str) -> str:
    """Return the configured model, or the provider default when unset."""
    configured = model.strip()
    if configured:
        return configured
    return default_model(provider) or DEFAULT_PLANNER_MODEL


def planner_config_from(config: ButterConfig) -> PlannerConfig:
    """Build a validated PlannerConfig from the loaded ButterConfig."""
    provider = (config.planner_provider or DEFAULT_PLANNER_PROVIDER).strip().lower()
    if not provider:
        provider = DEFAULT_PLANNER_PROVIDER
    mode = (config.planner_mode or "off").strip().lower()
    approve = (config.planner_approve or "ask").strip().lower()
    review = (config.planner_review or "unit").strip().lower()
    if mode not in PLANNER_MODES:
        raise PlannerConfigError(
            f"Invalid planner.mode {config.planner_mode!r}; use {', '.join(PLANNER_MODES)}."
        )
    if approve not in PLANNER_APPROVE_MODES:
        raise PlannerConfigError(
            "Invalid planner.approve "
            f"{config.planner_approve!r}; use {', '.join(PLANNER_APPROVE_MODES)}."
        )
    if review not in PLANNER_REVIEW_MODES:
        raise PlannerConfigError(
            "Invalid planner.review "
            f"{config.planner_review!r}; use {', '.join(PLANNER_REVIEW_MODES)}."
        )
    if config.planner_max_plan_tokens < 1:
        raise PlannerConfigError("planner.max_plan_tokens must be >= 1.")
    if config.planner_max_task_tokens < 0:
        raise PlannerConfigError("planner.max_task_tokens must be >= 0.")
    return PlannerConfig(
        provider=provider,
        model=resolve_planner_model(provider, config.planner_model),
        base_url=(config.planner_base_url or "").strip(),
        max_plan_tokens=int(config.planner_max_plan_tokens),
        max_task_tokens=int(config.planner_max_task_tokens),
        review=review,
        mode=mode,
        approve=approve,
        confirm_send=bool(config.planner_confirm_send),
        review_before_apply=bool(getattr(config, "planner_review_before_apply", False)),
        peak_hours=str(getattr(config, "planner_peak_hours", "00:30-16:30") or "").strip(),
        warn_peak=bool(getattr(config, "planner_warn_peak", True)),
    )


def default_planner_config() -> PlannerConfig:
    """Return the inert planner configuration (mode off)."""
    return PlannerConfig()
