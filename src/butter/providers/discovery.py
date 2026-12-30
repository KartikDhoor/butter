"""Live model discovery across Ollama, local GGUF (llama.cpp), and cloud presets."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx


@dataclass(frozen=True)
class ModelChoice:
    """One selectable model entry in the TUI model picker."""

    provider: str
    model: str
    source: str  # "ollama" | "llama.cpp" | "cloud"
    detail: str = ""


CLOUD_MODEL_CHOICES: tuple[ModelChoice, ...] = (
    ModelChoice("gemini", "gemini-2.5-flash", "cloud", "Google Gemini API"),
    ModelChoice("deepseek", "deepseek-chat", "cloud", "DeepSeek API"),
    ModelChoice("openai", "gpt-4o-mini", "cloud", "OpenAI API"),
)


def list_ollama_models(ollama_url: str, *, timeout_s: float = 1.5) -> list[ModelChoice]:
    """Query ``/api/tags`` on ``ollama_url`` and return installed Ollama models."""
    url = ollama_url.rstrip("/") + "/api/tags"
    try:
        resp = httpx.get(url, timeout=timeout_s)
        if resp.status_code != 200:
            return []
        data: Any = resp.json()
    except Exception:
        return []
    models = data.get("models") if isinstance(data, dict) else None
    if not isinstance(models, list):
        return []
    out: list[ModelChoice] = []
    for item in models:
        if not isinstance(item, dict):
            continue
        name = str(item.get("name", "")).strip()
        if not name:
            continue
        size_bytes = item.get("size")
        detail = "local Ollama"
        if isinstance(size_bytes, int) and size_bytes > 0:
            detail = f"Ollama · {size_bytes / (1024**3):.1f} GB"
        out.append(ModelChoice("ollama", name, "ollama", detail))
    return out


def list_gguf_models(models_dir: Path | None = None) -> list[ModelChoice]:
    """Scan ``models_dir`` (default ``~/.butter/models``) for local ``.gguf`` files."""
    root = models_dir if models_dir is not None else (Path.home() / ".butter" / "models")
    if not root.is_dir():
        return []
    out: list[ModelChoice] = []
    for path in sorted(root.rglob("*.gguf")):
        if path.is_file():
            size_gb = path.stat().st_size / (1024**3)
            out.append(ModelChoice("llama", str(path), "llama.cpp", f"GGUF · {size_gb:.1f} GB"))
    return out


def list_gemini_models(api_key: str, *, timeout_s: float = 2.5) -> list[ModelChoice]:
    """Query Google Gemini ``/v1beta/models`` using ``api_key`` for usable models."""
    cleaned = api_key.strip()
    if not cleaned:
        return []
    url = "https://generativelanguage.googleapis.com/v1beta/models"
    try:
        resp = httpx.get(url, params={"key": cleaned}, timeout=timeout_s)
        if resp.status_code != 200:
            return []
        data: Any = resp.json()
    except Exception:
        return []
    models = data.get("models") if isinstance(data, dict) else None
    if not isinstance(models, list):
        return []
    out: list[ModelChoice] = []
    for item in models:
        if not isinstance(item, dict):
            continue
        methods = item.get("supportedGenerationMethods")
        if isinstance(methods, list) and "generateContent" not in methods:
            continue
        raw_name = str(item.get("name", "")).strip()
        if not raw_name:
            continue
        short_id = raw_name[len("models/") :] if raw_name.startswith("models/") else raw_name
        if "embedding" in short_id.lower() or "aqa" in short_id.lower():
            continue
        disp = str(item.get("displayName", "")).strip()
        detail = f"Gemini · {disp}" if disp else "Gemini API · available"
        out.append(ModelChoice("gemini", short_id, "cloud", detail))
    return out


def list_deepseek_models(api_key: str, *, timeout_s: float = 2.5) -> list[ModelChoice]:
    """Query DeepSeek ``/models`` using ``api_key`` for available models."""
    cleaned = api_key.strip()
    if not cleaned:
        return []
    try:
        resp = httpx.get(
            "https://api.deepseek.com/models",
            headers={"Authorization": f"Bearer {cleaned}"},
            timeout=timeout_s,
        )
        if resp.status_code != 200:
            return []
        data: Any = resp.json()
    except Exception:
        return []
    models = data.get("data") if isinstance(data, dict) else None
    if not isinstance(models, list):
        return []
    out: list[ModelChoice] = []
    for item in models:
        if not isinstance(item, dict):
            continue
        mid = str(item.get("id", "")).strip()
        if mid:
            out.append(ModelChoice("deepseek", mid, "cloud", "DeepSeek API · available"))
    return out


def discover_all_models(
    ollama_url: str,
    *,
    models_dir: Path | None = None,
    ollama_probe: Any = None,
    gemini_key: str | None = None,
    deepseek_key: str | None = None,
) -> list[ModelChoice]:
    """Return all available models: Ollama -> local GGUF -> live/preset cloud."""
    ollama_items = (
        ollama_probe(ollama_url) if ollama_probe is not None else list_ollama_models(ollama_url)
    )
    gguf_items = list_gguf_models(models_dir)
    cloud_items: list[ModelChoice] = []
    gemini_live = list_gemini_models(gemini_key) if gemini_key else []
    deepseek_live = list_deepseek_models(deepseek_key) if deepseek_key else []
    if gemini_live:
        cloud_items.extend(gemini_live)
    else:
        hint = "key set (offline/fallback)" if gemini_key else "add key in Settings"
        cloud_items.append(ModelChoice("gemini", "gemini-2.5-flash", "cloud", f"Gemini · {hint}"))
    if deepseek_live:
        cloud_items.extend(deepseek_live)
    else:
        hint = "key set (offline/fallback)" if deepseek_key else "add key in Settings"
        cloud_items.append(ModelChoice("deepseek", "deepseek-chat", "cloud", f"DeepSeek · {hint}"))
    cloud_items.append(ModelChoice("openai", "gpt-4o-mini", "cloud", "OpenAI API"))
    return [*ollama_items, *gguf_items, *cloud_items]
