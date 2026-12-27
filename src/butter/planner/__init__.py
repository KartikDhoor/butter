"""Optional planner role: consent, outbound guard, plan schema, approval (Phase 8)."""

from butter.planner.approval import (
    ApprovalResult,
    drop_unit,
    edit_unit,
    edit_unit_interactive,
    format_plan_panel,
    list_plans,
    load_plan,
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
    ConsentRecord,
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
    load_ignore_patterns,
)
from butter.planner.prompts import PROMPT_VERSION, build_plan_prompt
from butter.planner.provider import (
    PlannerCallError,
    PlannerGateway,
    PlannerResponse,
    build_planner_provider,
)
from butter.planner.runtime import (
    PlannerRuntime,
    PlanOutcome,
    extract_task_files,
    planner_runtime_from_config,
)
from butter.planner.schema import (
    Plan,
    PlanParseError,
    PlanUnit,
    PlanValidationError,
    parse_plan,
    validate_plan,
)

__all__ = [
    "PROMPT_VERSION",
    "ApprovalResult",
    "ConsentError",
    "ConsentRecord",
    "OutboundPayload",
    "OutboundPayloadError",
    "OutboundSection",
    "Plan",
    "PlanOutcome",
    "PlanParseError",
    "PlanUnit",
    "PlanValidationError",
    "PlannerCallError",
    "PlannerConfig",
    "PlannerConfigError",
    "PlannerGateway",
    "PlannerResponse",
    "PlannerRuntime",
    "build_outbound",
    "build_plan_prompt",
    "build_planner_provider",
    "consent_explanation",
    "drop_unit",
    "edit_unit",
    "edit_unit_interactive",
    "extract_task_files",
    "format_payload_preview",
    "format_plan_panel",
    "has_consent",
    "list_plans",
    "load_consent",
    "load_ignore_patterns",
    "load_plan",
    "parse_plan",
    "planner_config_from",
    "planner_runtime_from_config",
    "request_approval",
    "revalidate",
    "revoke_consent",
    "save_consent",
    "save_plan",
    "validate_plan",
]
