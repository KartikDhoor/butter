"""API key lookup for cloud providers (Part 2 Section 9.3, Part 3 Section 15.4).

Lookup order:
1. Environment variable (provider-specific name, or `api_key_env` from config)
2. OS keyring (optional `keyring` package, service "butter")
3. `~/.butter/config.toml` under `[providers.<provider>] api_key` (least secure)
"""

from __future__ import annotations

import os
import stat
import tomllib
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import tomli_w

PROVIDER_KEY_ENV: dict[str, str] = {
    "gemini": "GEMINI_API_KEY",
    "openai": "OPENAI_API_KEY",
    "deepseek": "DEEPSEEK_API_KEY",
    "groq": "GROQ_API_KEY",
    "openrouter": "OPENROUTER_API_KEY",
    "tavily": "TAVILY_API_KEY",
    "exa": "EXA_API_KEY",
}


def key_env_var(provider: str) -> str:
    """Return the environment variable name checked for `provider` by default."""
    name = provider.strip().lower()
    return PROVIDER_KEY_ENV.get(name, f"{name.upper().replace('-', '_')}_API_KEY")


@dataclass(frozen=True)
class ResolvedKey:
    """Result of an API key lookup, including which source won."""

    provider: str
    api_key: str | None
    source: str
    warning: str | None = None


def _read_provider_config(config_dir: Path, provider: str) -> dict[str, Any]:
    """Read the `[providers.<provider>]` table from the global config.toml."""
    toml_path = config_dir / "config.toml"
    if not toml_path.is_file():
        return {}
    try:
        with toml_path.open("rb") as f:
            data = tomllib.load(f)
    except (OSError, tomllib.TOMLDecodeError):
        return {}
    providers = data.get("providers")
    if not isinstance(providers, dict):
        return {}
    section = providers.get(provider)
    return section if isinstance(section, dict) else {}


def _default_keyring() -> Any:
    """Import the optional keyring package, returning None when unavailable."""
    try:
        import importlib

        return importlib.import_module("keyring")
    except Exception:
        return None


def _read_credentials_file(config_dir: Path) -> dict[str, str]:
    """Read ``~/.butter/credentials.toml`` mapping provider -> secret."""
    cred_path = config_dir / "credentials.toml"
    if not cred_path.is_file():
        return {}
    try:
        with cred_path.open("rb") as fh:
            data = tomllib.load(fh)
    except (OSError, tomllib.TOMLDecodeError):
        return {}
    out: dict[str, str] = {}
    for k, v in data.items():
        if isinstance(k, str) and isinstance(v, str) and v:
            out[k.strip().lower()] = v
    return out


def save_secret(
    provider: str,
    secret: str,
    *,
    global_config_dir: Path | None = None,
    keyring_backend: Any = None,
) -> str:
    """Save ``secret`` in OS keyring if available, else ``~/.butter/credentials.toml``."""
    name = provider.strip().lower()
    cleaned = secret.strip()
    if not name or not cleaned:
        raise ValueError("Provider name and secret must be non-empty.")

    keyring_mod = keyring_backend if keyring_backend is not None else _default_keyring()
    if keyring_mod is not None:
        try:
            keyring_mod.set_password("butter", name, cleaned)
            return "OS keyring (service 'butter')"
        except Exception:
            pass

    config_dir = (
        global_config_dir if global_config_dir is not None else (Path.home() / ".butter")
    )
    config_dir.mkdir(parents=True, exist_ok=True)
    cred_path = config_dir / "credentials.toml"
    existing = _read_credentials_file(config_dir)
    existing[name] = cleaned
    cred_path.write_bytes(tomli_w.dumps(existing).encode("utf-8"))
    if os.name != "nt":
        try:
            os.chmod(cred_path, 0o600)
        except OSError:
            pass
    return str(cred_path)


def list_auth_statuses(
    *,
    env: Mapping[str, str] | None = None,
    global_config_dir: Path | None = None,
    keyring_backend: Any = None,
) -> list[dict[str, str]]:
    """Return non-secret auth/key status rows for all supported providers."""
    rows: list[dict[str, str]] = [
        {"provider": "ollama", "kind": "local", "status": "no key required", "source": "local"},
        {"provider": "llama.cpp", "kind": "local", "status": "no key required", "source": "local"},
    ]
    for name in ("gemini", "deepseek", "openai", "groq", "openrouter", "tavily", "exa"):
        resolved = resolve_api_key(
            name,
            env=env,
            global_config_dir=global_config_dir,
            keyring_backend=keyring_backend,
        )
        kind = "web" if name in ("tavily", "exa") else "cloud-llm"
        rows.append(
            {
                "provider": name,
                "kind": kind,
                "status": "configured" if resolved.api_key else "not set",
                "source": resolved.source if resolved.api_key else "-",
            }
        )
    return rows


def resolve_api_key(
    provider: str,
    *,
    env: Mapping[str, str] | None = None,
    global_config_dir: Path | None = None,
    keyring_backend: Any = None,
) -> ResolvedKey:
    """Resolve an API key for `provider` in env -> keyring -> config order."""
    name = provider.strip().lower()
    config_dir = (
        global_config_dir if global_config_dir is not None else (Path.home() / ".butter")
    )
    provider_cfg = _read_provider_config(config_dir, name)

    # 1. Environment variable
    configured_env = provider_cfg.get("api_key_env")
    env_var = (
        str(configured_env)
        if isinstance(configured_env, str) and configured_env.strip()
        else key_env_var(name)
    )
    env_map = env if env is not None else os.environ
    env_value = env_map.get(env_var)
    if env_value:
        return ResolvedKey(provider=name, api_key=env_value, source=f"env ({env_var})")

    # 2. OS keyring (optional)
    keyring_mod = keyring_backend if keyring_backend is not None else _default_keyring()
    if keyring_mod is not None:
        try:
            keyring_value = keyring_mod.get_password("butter", name)
        except Exception:
            keyring_value = None
        if isinstance(keyring_value, str) and keyring_value:
            return ResolvedKey(provider=name, api_key=keyring_value, source="keyring")

    # 2b. Dedicated credentials.toml (restricted fallback)
    cred_value = _read_credentials_file(config_dir).get(name)
    if cred_value:
        return ResolvedKey(
            provider=name,
            api_key=cred_value,
            source=f"credentials ({config_dir / 'credentials.toml'})",
        )

    # 3. Config file (least secure)
    config_value = provider_cfg.get("api_key")
    if isinstance(config_value, str) and config_value:
        toml_path = config_dir / "config.toml"
        warning = (
            f"API key for '{name}' loaded from {toml_path} "
            "(least-secure; prefer env var or OS keyring)."
        )
        if os.name != "nt":
            try:
                mode = stat.S_IMODE(toml_path.stat().st_mode)
                if mode & 0o077:
                    warning += f" File permissions are wide ({oct(mode)}); restrict with chmod 600."
            except OSError:
                pass
        return ResolvedKey(
            provider=name,
            api_key=config_value,
            source=f"config ({toml_path})",
            warning=warning,
        )

    return ResolvedKey(provider=name, api_key=None, source="missing")
