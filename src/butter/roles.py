"""Interaction modes (Ask | Plan | Act) and per-role model settings (Sessions 9.12-9.16)."""

from __future__ import annotations

import re
import tomllib
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Literal

import tomli_w

from butter.permissions import PermissionMode

CLOUD_PROVIDERS = frozenset({"gemini", "deepseek", "openai"})
KNOWN_PROVIDERS = frozenset({"ollama", "llama_cpp", "llama-server", *CLOUD_PROVIDERS})
VALID_SEARCH_BACKENDS = frozenset({"none", "searxng", "ddgs", "tavily", "exa"})
_MODE_ID_RE = re.compile(r"^[a-z0-9][a-z0-9-_]{0,63}$")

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


@dataclass
class CustomMode:
    """Named multi-role orchestration mode (Planner -> Researcher -> Worker -> Reviewer)."""

    id: str
    label: str
    planner: RoleEndpoint
    worker: RoleEndpoint
    reviewer: RoleEndpoint
    researcher: RoleEndpoint = field(
        default_factory=lambda: RoleEndpoint("ollama", "qwen2.5-coder:3b")
    )
    search_backend: str = "none"
    max_worker_retries: int = 2
    max_steps: int = 20
    preset: bool = False

    @property
    def has_cloud(self) -> bool:
        return any(
            ep.provider.lower() in CLOUD_PROVIDERS
            for ep in (self.planner, self.researcher, self.worker, self.reviewer)
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "label": self.label,
            "planner": asdict(self.planner),
            "researcher": asdict(self.researcher),
            "worker": asdict(self.worker),
            "reviewer": asdict(self.reviewer),
            "search_backend": self.search_backend,
            "max_worker_retries": self.max_worker_retries,
            "max_steps": self.max_steps,
            "preset": self.preset,
            "has_cloud": self.has_cloud,
        }


BUILTIN_PRESET_MODES: tuple[CustomMode, ...] = (
    CustomMode(
        id="local-duo",
        label="Local small (3B/7B)",
        planner=RoleEndpoint("ollama", "qwen2.5-coder:7b"),
        researcher=RoleEndpoint("ollama", "qwen2.5-coder:3b"),
        worker=RoleEndpoint("ollama", "qwen2.5-coder:3b"),
        reviewer=RoleEndpoint("ollama", "qwen2.5-coder:7b"),
        search_backend="none",
        preset=True,
    ),
    CustomMode(
        id="hybrid-cloud-plan",
        label="Cloud plan + local build",
        planner=RoleEndpoint("deepseek", "deepseek-chat"),
        researcher=RoleEndpoint("ollama", "qwen2.5-coder:3b"),
        worker=RoleEndpoint("ollama", "qwen2.5-coder:7b"),
        reviewer=RoleEndpoint("ollama", "qwen2.5-coder:7b"),
        search_backend="searxng",
        preset=True,
    ),
    CustomMode(
        id="all-cloud",
        label="All cloud",
        planner=RoleEndpoint("gemini", "gemini-2.5-flash"),
        researcher=RoleEndpoint("gemini", "gemini-2.5-flash"),
        worker=RoleEndpoint("deepseek", "deepseek-chat"),
        reviewer=RoleEndpoint("gemini", "gemini-2.5-flash"),
        search_backend="searxng",
        preset=True,
    ),
)


def validate_mode_id(mode_id: str) -> str:
    cleaned = mode_id.strip().lower()
    if not _MODE_ID_RE.match(cleaned):
        raise ValueError("Mode id must be 1-64 lowercase chars (a-z, 0-9, '-', '_').")
    return cleaned


def _parse_role_endpoint(raw: Any, default: RoleEndpoint) -> RoleEndpoint:
    if not isinstance(raw, dict):
        return default
    prov = str(raw.get("provider") or default.provider).strip().lower()
    mod = str(raw.get("model") or default.model).strip()
    return RoleEndpoint(provider=prov, model=mod)


def _read_modes_toml(path: Path) -> dict[str, CustomMode]:
    if not path.is_file():
        return {}
    try:
        with path.open("rb") as fh:
            data = tomllib.load(fh)
    except (OSError, tomllib.TOMLDecodeError):
        return {}
    raw_modes = data.get("modes")
    if not isinstance(raw_modes, dict):
        return {}
    out: dict[str, CustomMode] = {}
    for mid, cfg in raw_modes.items():
        if not isinstance(cfg, dict):
            continue
        try:
            slug = validate_mode_id(str(mid))
        except ValueError:
            continue
        backend = str(cfg.get("search_backend") or "none").strip().lower()
        if backend not in VALID_SEARCH_BACKENDS:
            backend = "none"
        out[slug] = CustomMode(
            id=slug,
            label=str(cfg.get("label") or slug),
            planner=_parse_role_endpoint(
                cfg.get("planner"), RoleEndpoint("ollama", "qwen2.5-coder:7b")
            ),
            researcher=_parse_role_endpoint(
                cfg.get("researcher"), RoleEndpoint("ollama", "qwen2.5-coder:3b")
            ),
            worker=_parse_role_endpoint(
                cfg.get("worker"), RoleEndpoint("ollama", "qwen2.5-coder:3b")
            ),
            reviewer=_parse_role_endpoint(
                cfg.get("reviewer"), RoleEndpoint("ollama", "qwen2.5-coder:7b")
            ),
            search_backend=backend,
            max_worker_retries=max(0, int(cfg.get("max_worker_retries", 2))),
            max_steps=max(1, min(50, int(cfg.get("max_steps", 20)))),
            preset=False,
        )
    return out


def load_custom_modes(
    workspace_root: Path | None,
    global_modes_path: Path | None = None,
) -> list[CustomMode]:
    """Load built-in presets, global modes, and workspace modes (workspace wins)."""
    presets = {m.id: m for m in BUILTIN_PRESET_MODES}
    gpath = global_modes_path or (Path.home() / ".butter" / "modes.toml")
    merged: dict[str, CustomMode] = dict(presets)
    for mid, mode in _read_modes_toml(gpath).items():
        if mid not in presets:
            merged[mid] = mode
    if workspace_root is not None:
        wpath = workspace_root / ".butter" / "modes.toml"
        for mid, mode in _read_modes_toml(wpath).items():
            if mid not in presets:
                merged[mid] = mode
    return list(merged.values())


def save_custom_mode(mode: CustomMode, config_path: Path) -> Path:
    """Persist a user custom mode to TOML (presets cannot be overwritten)."""
    slug = validate_mode_id(mode.id)
    if any(p.id == slug for p in BUILTIN_PRESET_MODES):
        raise ValueError(f"Preset '{slug}' is read-only. Duplicate it with a new id.")
    existing: dict[str, Any] = {}
    if config_path.is_file():
        try:
            with config_path.open("rb") as fh:
                loaded = tomllib.load(fh)
            if isinstance(loaded, dict):
                existing = loaded
        except (OSError, tomllib.TOMLDecodeError):
            existing = {}
    modes_tbl = dict(existing.get("modes") or {})
    modes_tbl[slug] = {
        "label": mode.label.strip() or slug,
        "planner": asdict(mode.planner),
        "researcher": asdict(mode.researcher),
        "worker": asdict(mode.worker),
        "reviewer": asdict(mode.reviewer),
        "search_backend": mode.search_backend,
        "max_worker_retries": int(mode.max_worker_retries),
        "max_steps": int(mode.max_steps),
    }
    existing["modes"] = modes_tbl
    config_path.parent.mkdir(parents=True, exist_ok=True)
    config_path.write_bytes(tomli_w.dumps(existing).encode("utf-8"))
    return config_path


def delete_custom_mode(mode_id: str, config_path: Path) -> bool:
    """Delete a user custom mode from TOML (presets cannot be deleted)."""
    slug = validate_mode_id(mode_id)
    if any(p.id == slug for p in BUILTIN_PRESET_MODES):
        raise ValueError(f"Preset '{slug}' cannot be deleted.")
    if not config_path.is_file():
        return False
    try:
        with config_path.open("rb") as fh:
            existing = tomllib.load(fh)
    except (OSError, tomllib.TOMLDecodeError):
        return False
    modes_tbl = dict(existing.get("modes") or {})
    if slug not in modes_tbl:
        return False
    del modes_tbl[slug]
    existing["modes"] = modes_tbl
    config_path.write_bytes(tomli_w.dumps(existing).encode("utf-8"))
    return True


def validate_custom_mode(
    mode: CustomMode, installed_ollama: set[str] | None = None
) -> dict[str, Any]:
    """Validate providers, model names, and warn about local model swapping."""
    errors: list[str] = []
    warnings: list[str] = []
    for role_name, ep in (
        ("planner", mode.planner),
        ("researcher", mode.researcher),
        ("worker", mode.worker),
        ("reviewer", mode.reviewer),
    ):
        prov = ep.provider.strip().lower()
        if prov not in KNOWN_PROVIDERS:
            errors.append(f"{role_name}: unknown provider '{ep.provider}'.")
        if not ep.model.strip():
            errors.append(f"{role_name}: model cannot be empty.")
        elif prov == "ollama" and installed_ollama is not None and ep.model not in installed_ollama:
            warnings.append(
                f"{role_name}: '{ep.model}' not found in local Ollama "
                f"(run 'ollama pull {ep.model}')."
            )
    if mode.search_backend.strip().lower() not in VALID_SEARCH_BACKENDS:
        errors.append(f"search_backend: unknown backend '{mode.search_backend}'.")
    local_models = {
        ep.model
        for ep in (mode.planner, mode.researcher, mode.worker, mode.reviewer)
        if ep.provider.lower() == "ollama" and ep.model
    }
    if len(local_models) > 1:
        warnings.append(
            "Multiple local Ollama models configured; Ollama may swap models between stages."
        )
    return {"ok": len(errors) == 0, "errors": errors, "warnings": warnings}
