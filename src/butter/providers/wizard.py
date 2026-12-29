"""Interactive first-run setup wizard (Session 9.3, zero-login offline-first)."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import TextIO

from butter.providers.keys import save_secret


def needs_first_run_wizard(global_config_dir: Path | None = None) -> bool:
    """Return True when neither global config.toml nor credentials.toml exists yet."""
    g_dir = global_config_dir if global_config_dir is not None else (Path.home() / ".butter")
    return not (g_dir / "config.toml").exists() and not (g_dir / "credentials.toml").exists()


def run_first_run_wizard(
    input_fn: Callable[[str], str],
    key_input_fn: Callable[[str], str],
    output: TextIO,
    *,
    global_config_dir: Path | None = None,
) -> dict[str, str]:
    """Optional zero-login first-run setup for local or cloud LLM + web search keys."""
    output.write(
        "Butter First-Run Setup (no account or login required)\n"
        "  1) Local offline (Ollama / llama.cpp) - no API key needed (Recommended)\n"
        "  2) Cloud LLM (Gemini / DeepSeek / OpenAI) - paste your own API key once\n"
    )
    output.flush()
    choice = input_fn("Choose setup [1/2, Enter to skip]: ").strip()
    result: dict[str, str] = {"provider": "ollama"}
    if choice == "2":
        pname = input_fn("Cloud provider (gemini / deepseek / openai): ").strip().lower()
        if pname in ("gemini", "deepseek", "openai"):
            secret = key_input_fn(f"API key for '{pname}' (hidden): ").strip()
            if secret:
                dest = save_secret(pname, secret, global_config_dir=global_config_dir)
                output.write(f"[setup] Saved '{pname}' key to {dest}.\n")
                result["provider"] = pname

    web_choice = (
        input_fn("Optional web search key? [tavily / exa / Enter to skip]: ")
        .strip()
        .lower()
    )
    if web_choice in ("tavily", "exa"):
        wsecret = key_input_fn(f"API key for '{web_choice}' (hidden): ").strip()
        if wsecret:
            dest = save_secret(web_choice, wsecret, global_config_dir=global_config_dir)
            output.write(f"[setup] Saved '{web_choice}' key to {dest}.\n")
            result["search_backend"] = web_choice
    output.flush()
    return result
