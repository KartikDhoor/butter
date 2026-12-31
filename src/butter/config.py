"""Layered configuration schema and loader for Butter (Part 4 Section 3, Session 3.1).

Precedence order (lowest to highest):
1. Built-in defaults
2. Global config (~/.butter/config.toml or ~/.butter/config.json)
3. Project config (<workspace>/.butter/config.toml or .json)
4. Environment variables (BUTTER_*)
5. CLI flags
"""

from __future__ import annotations

import json
import os
import tomllib
from collections.abc import Mapping
from dataclasses import asdict, dataclass, field, fields
from pathlib import Path
from typing import Any

from butter.session.audit import mask_value


@dataclass
class ButterConfig:
    """Typed runtime configuration for Butter."""

    provider: str = "ollama"
    model: str = "qwen2.5-coder:3b"
    mode: str = "ask"
    num_ctx: int = 8192
    max_turns: int = 15
    temperature: float = 0.2
    keep_alive: str = "10m"
    ollama_url: str = "http://localhost:11434"
    connect_timeout: float = 10.0
    first_token_timeout: float = 60.0
    chunk_gap_timeout: float = 30.0
    skip_post_tool_summary: bool = True
    offline: bool = False
    no_web: bool = False
    search_backend: str = ""
    search_boost_domains: tuple[str, ...] = (
        "python.org",
        "docs.",
        "pypi.org",
        "npmjs.com",
        "github.com",
        "developer.mozilla.org",
        "readthedocs.io",
        "stackoverflow.com",
    )
    search_demote_domains: tuple[str, ...] = (
        "facebook.com",
        "instagram.com",
        "tiktok.com",
        "pinterest.com",
        "quora.com",
    )
    tavily_api_key: str = ""
    exa_api_key: str = ""
    memory_inject: bool = True
    memory_max_inject: int = 3
    memory_floor: float = 0.0
    memory_soft_cap: int = 200
    edit_fuzzy_threshold: float = 0.90
    llama_binary: str = "auto"
    llama_attach: str = ""
    llama_vram_mb: int = 0
    llama_models_dir: str = ""
    health_ladder: bool = True
    usage_weekly_token_budget: int = 0
    usage_daily_usd_cap: float = 0.0
    pricing: dict[str, Any] = field(default_factory=dict)
    # Planner (Phase 8): the planner stays off by default.
    planner_provider: str = "deepseek"
    planner_model: str = ""
    planner_base_url: str = ""
    planner_max_plan_tokens: int = 4000
    planner_max_task_tokens: int = 0
    planner_review: str = "unit"
    planner_mode: str = "off"
    planner_approve: str = "ask"
    planner_confirm_send: bool = True
    planner_review_before_apply: bool = False
    # DeepSeek UTC peak window (off-peak 16:30-00:30 UTC; DeepSeek docs, checked 2026-04-24).
    planner_peak_hours: str = "00:30-16:30"
    planner_warn_peak: bool = True


@dataclass(frozen=True)
class LoadedConfig:
    """Resolved ButterConfig paired with the winning source for every field."""

    config: ButterConfig
    sources: dict[str, str]


_FIELD_TYPES: dict[str, type[Any]] = {
    "provider": str,
    "model": str,
    "mode": str,
    "num_ctx": int,
    "max_turns": int,
    "temperature": float,
    "keep_alive": str,
    "ollama_url": str,
    "connect_timeout": float,
    "first_token_timeout": float,
    "chunk_gap_timeout": float,
    "skip_post_tool_summary": bool,
    "offline": bool,
    "no_web": bool,
    "search_backend": str,
    "tavily_api_key": str,
    "exa_api_key": str,
    "memory_inject": bool,
    "memory_max_inject": int,
    "memory_floor": float,
    "memory_soft_cap": int,
    "edit_fuzzy_threshold": float,
    "llama_binary": str,
    "llama_attach": str,
    "llama_vram_mb": int,
    "llama_models_dir": str,
    "health_ladder": bool,
    "usage_weekly_token_budget": int,
    "usage_daily_usd_cap": float,
    "pricing": dict,
    "planner_provider": str,
    "planner_model": str,
    "planner_base_url": str,
    "planner_max_plan_tokens": int,
    "planner_max_task_tokens": int,
    "planner_review": str,
    "planner_mode": str,
    "planner_approve": str,
    "planner_confirm_send": bool,
    "planner_review_before_apply": bool,
    "planner_peak_hours": str,
    "planner_warn_peak": bool,
}

_MEMORY_FIELDS: dict[str, str] = {
    "inject": "memory_inject",
    "max_inject": "memory_max_inject",
    "floor": "memory_floor",
    "soft_cap": "memory_soft_cap",
}

_EDIT_FIELDS: dict[str, str] = {
    "fuzzy_threshold": "edit_fuzzy_threshold",
}

_LLAMA_FIELDS: dict[str, str] = {
    "binary": "llama_binary",
    "attach": "llama_attach",
    "vram_mb": "llama_vram_mb",
    "models_dir": "llama_models_dir",
}

_HEALTH_FIELDS: dict[str, str] = {
    "ladder": "health_ladder",
}

_USAGE_FIELDS: dict[str, str] = {
    "weekly_token_budget": "usage_weekly_token_budget",
    "daily_usd_cap": "usage_daily_usd_cap",
}

_WEB_FIELDS: tuple[str, ...] = (
    "search_backend",
    "tavily_api_key",
    "exa_api_key",
)

_PLANNER_FIELDS: dict[str, str] = {
    "provider": "planner_provider",
    "model": "planner_model",
    "base_url": "planner_base_url",
    "max_plan_tokens": "planner_max_plan_tokens",
    "max_task_tokens": "planner_max_task_tokens",
    "review": "planner_review",
    "mode": "planner_mode",
    "approve": "planner_approve",
    "confirm_send": "planner_confirm_send",
    "review_before_apply": "planner_review_before_apply",
    "peak_hours": "planner_peak_hours",
    "warn_peak": "planner_warn_peak",
}

PLANNER_MODES: tuple[str, ...] = ("off", "auto", "always")
PLANNER_APPROVE_MODES: tuple[str, ...] = ("ask", "auto", "never")
PLANNER_REVIEW_MODES: tuple[str, ...] = ("unit", "final", "off")


def _layer_values(data: dict[str, Any]) -> dict[str, Any]:
    """Collect flat keys and `[web]` section keys from one config layer."""
    values = {
        key: raw
        for key, raw in data.items()
        if key in _FIELD_TYPES and raw is not None
    }
    web = data.get("web")
    if isinstance(web, dict):
        for key in _WEB_FIELDS:
            raw = web.get(key)
            if raw is not None:
                values[key] = raw
    memory = data.get("memory")
    if isinstance(memory, dict):
        for sub_key, field_key in _MEMORY_FIELDS.items():
            raw = memory.get(sub_key)
            if raw is not None:
                values[field_key] = raw
    edit = data.get("edit")
    if isinstance(edit, dict):
        for sub_key, field_key in _EDIT_FIELDS.items():
            raw = edit.get(sub_key)
            if raw is not None:
                values[field_key] = raw
    llama = data.get("llama")
    if isinstance(llama, dict):
        for sub_key, field_key in _LLAMA_FIELDS.items():
            raw = llama.get(sub_key)
            if raw is not None:
                values[field_key] = raw
    health = data.get("health")
    if isinstance(health, dict):
        for sub_key, field_key in _HEALTH_FIELDS.items():
            raw = health.get(sub_key)
            if raw is not None:
                values[field_key] = raw
    usage = data.get("usage")
    if isinstance(usage, dict):
        for sub_key, field_key in _USAGE_FIELDS.items():
            raw = usage.get(sub_key)
            if raw is not None:
                values[field_key] = raw
    planner = data.get("planner")
    if isinstance(planner, dict):
        for sub_key, field_key in _PLANNER_FIELDS.items():
            raw = planner.get(sub_key)
            if raw is not None:
                values[field_key] = raw
    pricing = data.get("pricing")
    if isinstance(pricing, dict):
        values["pricing"] = {
            str(model): dict(entry)
            for model, entry in pricing.items()
            if isinstance(entry, dict)
        }
    return values


def _coerce_value(key: str, raw: Any) -> Any:
    """Coerce a raw config value to the expected field type."""
    if key == "llama_attach" and isinstance(raw, bool):
        # `attach = true` means "attach to the default local server URL"; a
        # string value is either a full URL or "true" for the same default.
        if raw:
            from butter.providers.cloud import llama_default_base_url

            return llama_default_base_url()
        return ""
    value = _coerce_typed(key, raw)
    if key == "memory_soft_cap" and value < 1:
        raise ValueError(
            f"Invalid value for 'memory_soft_cap': {value!r} (must be >= 1)"
        )
    if key == "edit_fuzzy_threshold" and not (0.0 < value <= 1.0):
        raise ValueError(
            f"Invalid value for 'edit.fuzzy_threshold': {value!r} (must be > 0 and <= 1)"
        )
    if key == "planner_mode" and value not in PLANNER_MODES:
        raise ValueError(
            f"Invalid value for 'planner.mode': {value!r} (use one of {', '.join(PLANNER_MODES)})"
        )
    if key == "planner_approve" and value not in PLANNER_APPROVE_MODES:
        raise ValueError(
            f"Invalid value for 'planner.approve': {value!r} "
            f"(use one of {', '.join(PLANNER_APPROVE_MODES)})"
        )
    if key == "planner_review" and value not in PLANNER_REVIEW_MODES:
        raise ValueError(
            f"Invalid value for 'planner.review': {value!r} "
            f"(use one of {', '.join(PLANNER_REVIEW_MODES)})"
        )
    if key == "planner_max_plan_tokens" and value < 1:
        raise ValueError(
            f"Invalid value for 'planner.max_plan_tokens': {value!r} (must be >= 1)"
        )
    if key == "planner_max_task_tokens" and value < 0:
        raise ValueError(
            f"Invalid value for 'planner.max_task_tokens': {value!r} (must be >= 0)"
        )
    return value


def _coerce_typed(key: str, raw: Any) -> Any:
    """Coerce a raw config value to its field type without range checks."""
    target = _FIELD_TYPES[key]
    if isinstance(raw, target) and not (target is int and isinstance(raw, bool)):
        return raw
    if target is dict:
        raise ValueError(f"Invalid table value for '{key}': {raw!r} (expected a table)")
    if target is bool:
        if isinstance(raw, str):
            val = raw.strip().lower()
            if val in ("1", "true", "yes", "on"):
                return True
            if val in ("0", "false", "no", "off"):
                return False
            raise ValueError(f"Invalid boolean value for '{key}': {raw!r}")
        return bool(raw)
    if target is int:
        return int(raw)
    if target is float:
        return float(raw)
    return str(raw)


def _read_config_file(config_dir: Path) -> tuple[dict[str, Any], str | None]:
    """Read config.toml or config.json from config_dir if present."""
    toml_path = config_dir / "config.toml"
    if toml_path.is_file():
        with toml_path.open("rb") as f:
            data = tomllib.load(f)
        return (data if isinstance(data, dict) else {}), str(toml_path)

    json_path = config_dir / "config.json"
    if json_path.is_file():
        data = json.loads(json_path.read_text(encoding="utf-8"))
        return (data if isinstance(data, dict) else {}), str(json_path)

    return {}, None


def load_config(
    workspace_root: Path | None = None,
    global_config_dir: Path | None = None,
    env: Mapping[str, str] | None = None,
    flags: Mapping[str, Any] | None = None,
) -> LoadedConfig:
    """Load ButterConfig across all 5 layers and record each field's winning source."""
    defaults = ButterConfig()
    values: dict[str, Any] = asdict(defaults)
    sources: dict[str, str] = {f.name: "default" for f in fields(ButterConfig)}

    # 2. Global config
    g_dir = global_config_dir if global_config_dir is not None else (Path.home() / ".butter")
    g_data, g_path = _read_config_file(g_dir)
    def _apply_layer(
        layer: dict[str, Any], source_label: str
    ) -> None:
        for key, raw in layer.items():
            coerced = _coerce_value(key, raw)
            if key == "pricing":
                merged = dict(values.get("pricing") or {})
                merged.update(coerced)
                values[key] = merged
            else:
                values[key] = coerced
            sources[key] = source_label

    _apply_layer(_layer_values(g_data), f"global ({g_path})")

    # 3. Project config
    if workspace_root is not None:
        p_data, p_path = _read_config_file(workspace_root / ".butter")
        _apply_layer(_layer_values(p_data), f"project ({p_path})")

    # 4. Environment variables (BUTTER_<KEY>)
    env_map = env if env is not None else os.environ
    for key in _FIELD_TYPES:
        if key == "pricing":
            continue
        env_key = f"BUTTER_{key.upper()}"
        if env_key in env_map and env_map[env_key] != "":
            values[key] = _coerce_value(key, env_map[env_key])
            sources[key] = f"env ({env_key})"

    # 5. CLI flags
    if flags:
        for key, raw in flags.items():
            if key in _FIELD_TYPES and raw is not None:
                values[key] = _coerce_value(key, raw)
                sources[key] = "flag"

    return LoadedConfig(config=ButterConfig(**values), sources=sources)


def format_config_table(loaded: LoadedConfig) -> str:
    """Format resolved config values and their sources for /config."""
    data = mask_value(asdict(loaded.config))
    key_w = max(len(k) for k in data)
    val_w = max(len(str(v)) for v in data.values())
    lines = [
        f"{'Key'.ljust(key_w)}  {'Value'.ljust(val_w)}  Source",
        f"{'-' * key_w}  {'-' * val_w}  {'-' * 20}",
    ]
    for key, val in data.items():
        src = loaded.sources.get(key, "default")
        lines.append(f"{key.ljust(key_w)}  {str(val).ljust(val_w)}  {src}")
    return "\n".join(lines)
