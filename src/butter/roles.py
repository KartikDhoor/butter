"""Interaction modes (Ask | Plan | Act) and per-role model settings (Sessions 9.12-9.16)."""

from __future__ import annotations

import tomllib
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Literal

import tomli_w

from butter.permissions import PermissionMode

InteractionMode = Literal["ask", "plan", "act"]
RoleName = Literal["ask", "planner", "worker", "reviewer"]

VALID_ROLES: tuple[RoleName, ...] = ("ask", "planner", "worker", "reviewer")
VALID_INTERACTION_MODES: tuple[InteractionMode, ...] = ("ask", "plan", "act")


def map_interaction_to_permission_mode(mode: str) -> PermissionMode:
    """Map user-facing ``Ask | Plan | Act`` to ``PermissionEngine`` mode."""
    normalized = mode.strip().lower()
    if normalized in ("ask", "plan"):
        return "plan"
    if normalized == "act":
        return "ask"
    if normalized in ("trusted", "locked"):
        return normalized  # type: ignore[return-value]
    raise ValueError(f"Unsupported interaction mode: '{mode}'")


@dataclass
class RoleEndpoint:
    """Provider + model pair for a single Butter role."""

    provider: str = "ollama"
    model: str = "qwen2.5-coder:3b"


@dataclass
class RoleSettings:
    """Unified interaction mode, per-role endpoints, and Phase 8 planner controls."""

    interaction_mode: str = "act"
    ask: RoleEndpoint = field(default_factory=lambda: RoleEndpoint("ollama", "qwen2.5-coder:3b"))
    planner: RoleEndpoint = field(default_factory=lambda: RoleEndpoint("deepseek", "deepseek-chat"))
    worker: RoleEndpoint = field(default_factory=lambda: RoleEndpoint("ollama", "qwen2.5-coder:7b"))
    reviewer: RoleEndpoint = field(
        default_factory=lambda: RoleEndpoint("ollama", "qwen2.5-coder:3b")
    )
    planner_mode: str = "off"
    planner_approve: str = "ask"
    planner_review: str = "unit"

    def get_role(self, role: str) -> RoleEndpoint:
        key = role.strip().lower()
        if key not in VALID_ROLES:
            raise ValueError(f"Unknown role '{role}'. Choose from: {', '.join(VALID_ROLES)}")
        return getattr(self, key)  # type: ignore[no-any-return]

    def set_role(self, role: str, provider: str, model: str) -> None:
        ep = self.get_role(role)
        if provider.strip():
            ep.provider = provider.strip().lower()
        if model.strip():
            ep.model = model.strip()

    def to_dict(self) -> dict[str, Any]:
        return {
            "mode": self.interaction_mode,
            "roles": {
                "ask": asdict(self.ask),
                "planner": asdict(self.planner),
                "worker": asdict(self.worker),
                "reviewer": asdict(self.reviewer),
            },
            "planner": {
                "mode": self.planner_mode,
                "approve": self.planner_approve,
                "review": self.planner_review,
            },
        }

    def model_entries(self) -> list[dict[str, Any]]:
        """Return non-secret model entries for ``/models`` and VS Code picker."""
        return [
            {"role": r, "provider": self.get_role(r).provider, "id": self.get_role(r).model}
            for r in VALID_ROLES
        ]

    def apply_patch(self, patch: dict[str, Any]) -> None:
        """Apply validated partial updates to mode, roles, or planner settings."""
        if "mode" in patch:
            raw_mode = str(patch["mode"]).strip().lower()
            map_interaction_to_permission_mode(raw_mode)
            self.interaction_mode = raw_mode
        roles_patch = patch.get("roles")
        if isinstance(roles_patch, dict):
            for rname, cfg in roles_patch.items():
                if rname in VALID_ROLES and isinstance(cfg, dict):
                    self.set_role(
                        rname,
                        str(cfg.get("provider", "")),
                        str(cfg.get("model", "")),
                    )
        planner_patch = patch.get("planner")
        if isinstance(planner_patch, dict):
            if planner_patch.get("mode") in ("off", "auto", "always"):
                self.planner_mode = str(planner_patch["mode"])
            if planner_patch.get("approve") in ("ask", "auto", "never"):
                self.planner_approve = str(planner_patch["approve"])
            if planner_patch.get("review") in ("unit", "final", "off"):
                self.planner_review = str(planner_patch["review"])


def save_role_settings(settings: RoleSettings, config_path: Path) -> Path:
    """Persist non-secret role settings into ``config_path`` (preserving other tables)."""
    existing: dict[str, Any] = {}
    if config_path.is_file():
        try:
            with config_path.open("rb") as fh:
                loaded = tomllib.load(fh)
            if isinstance(loaded, dict):
                existing = loaded
        except (OSError, tomllib.TOMLDecodeError):
            existing = {}
    existing["roles"] = settings.to_dict()["roles"]
    raw_planner = existing.get("planner")
    planner_tbl = dict(raw_planner) if isinstance(raw_planner, dict) else {}
    planner_tbl.update(settings.to_dict()["planner"])
    existing["planner"] = planner_tbl
    config_path.parent.mkdir(parents=True, exist_ok=True)
    config_path.write_bytes(tomli_w.dumps(existing).encode("utf-8"))
    return config_path
