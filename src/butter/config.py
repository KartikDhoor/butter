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
from dataclasses import asdict, dataclass, fields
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
    offline: bool = False
    no_web: bool = False
    search_backend: str = ""
    tavily_api_key: str = ""
    exa_api_key: str = ""
    memory_inject: bool = True
    memory_max_inject: int = 3
    memory_floor: float = 0.0
    memory_soft_cap: int = 200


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
    "offline": bool,
    "no_web": bool,
    "search_backend": str,
    "tavily_api_key": str,
    "exa_api_key": str,
    "memory_inject": bool,
    "memory_max_inject": int,
    "memory_floor": float,
    "memory_soft_cap": int,
}

_MEMORY_FIELDS: dict[str, str] = {
    "inject": "memory_inject",
    "max_inject": "memory_max_inject",
    "floor": "memory_floor",
    "soft_cap": "memory_soft_cap",
}

_WEB_FIELDS: tuple[str, ...] = (
    "search_backend",
    "tavily_api_key",
    "exa_api_key",
)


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
    return values


def _coerce_value(key: str, raw: Any) -> Any:
    """Coerce a raw config value to the expected field type."""
    value = _coerce_typed(key, raw)
    if key == "memory_soft_cap" and value < 1:
        raise ValueError(
            f"Invalid value for 'memory_soft_cap': {value!r} (must be >= 1)"
        )
    return value


def _coerce_typed(key: str, raw: Any) -> Any:
    """Coerce a raw config value to its field type without range checks."""
    target = _FIELD_TYPES[key]
    if isinstance(raw, target) and not (target is int and isinstance(raw, bool)):
        return raw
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
    for key, raw in _layer_values(g_data).items():
        values[key] = _coerce_value(key, raw)
        sources[key] = f"global ({g_path})"

    # 3. Project config
    if workspace_root is not None:
        p_data, p_path = _read_config_file(workspace_root / ".butter")
        for key, raw in _layer_values(p_data).items():
            values[key] = _coerce_value(key, raw)
            sources[key] = f"project ({p_path})"

    # 4. Environment variables (BUTTER_<KEY>)
    env_map = env if env is not None else os.environ
    for key in _FIELD_TYPES:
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
