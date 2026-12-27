"""Per-model presets for context sizing, sampling, and compact tool schemas.

Implements Part 2 Section 9.4 & Part 3 Section 11.5 (Session 3.8).
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from typing import Literal

InstructionStyle = Literal["exact_diff", "goal_constraints", "full_context"]


@dataclass(frozen=True)
class ModelPreset:
    """Tuning preset for a model family or provider class."""

    name: str
    num_ctx: int
    temperature: float
    max_output: int
    tool_calling: Literal["native", "unreliable", "none"]
    short_descriptions: bool
    keep_alive: str = "10m"
    instruction_style: InstructionStyle = "exact_diff"
    max_files_per_task: int = 1


PRESETS: dict[str, ModelPreset] = {
    "qwen2.5-coder:7b": ModelPreset(
        name="qwen2.5-coder:7b",
        num_ctx=8192,
        temperature=0.2,
        max_output=1024,
        tool_calling="native",
        short_descriptions=True,
        keep_alive="10m",
        instruction_style="exact_diff",
        max_files_per_task=1,
    ),
    "qwen2.5-coder:32b": ModelPreset(
        name="qwen2.5-coder:32b",
        num_ctx=16384,
        temperature=0.2,
        max_output=2048,
        tool_calling="native",
        short_descriptions=False,
        keep_alive="10m",
        instruction_style="goal_constraints",
        max_files_per_task=3,
    ),
    "qwen2.5-coder:3b": ModelPreset(
        name="qwen2.5-coder:3b",
        num_ctx=6144,
        temperature=0.2,
        max_output=768,
        tool_calling="unreliable",
        short_descriptions=True,
        keep_alive="10m",
        instruction_style="exact_diff",
        max_files_per_task=1,
    ),
    "qwen2.5-coder:1.5b": ModelPreset(
        name="qwen2.5-coder:1.5b",
        num_ctx=4096,
        temperature=0.2,
        max_output=512,
        tool_calling="unreliable",
        short_descriptions=True,
        keep_alive="10m",
        instruction_style="exact_diff",
        max_files_per_task=1,
    ),
    "llama3.2": ModelPreset(
        name="llama3.2",
        num_ctx=6144,
        temperature=0.2,
        max_output=768,
        tool_calling="unreliable",
        short_descriptions=True,
        keep_alive="10m",
        instruction_style="exact_diff",
        max_files_per_task=1,
    ),
    "default-cloud": ModelPreset(
        name="default-cloud",
        num_ctx=32000,
        temperature=0.3,
        max_output=4096,
        tool_calling="native",
        short_descriptions=False,
        keep_alive="10m",
        instruction_style="full_context",
        max_files_per_task=12,
    ),
    "default-llama": ModelPreset(
        name="default-llama",
        num_ctx=8192,
        temperature=0.2,
        max_output=1024,
        tool_calling="native",
        short_descriptions=True,
        keep_alive="10m",
        instruction_style="exact_diff",
        max_files_per_task=1,
    ),
    "default-local": ModelPreset(
        name="default-local",
        num_ctx=6144,
        temperature=0.2,
        max_output=768,
        tool_calling="unreliable",
        short_descriptions=True,
        keep_alive="10m",
        instruction_style="exact_diff",
        max_files_per_task=1,
    ),
}

PRESET_ALIASES: dict[str, str] = {
    "7b": "qwen2.5-coder:7b",
    "30b": "qwen2.5-coder:32b",
    "32b": "qwen2.5-coder:32b",
    "3b": "qwen2.5-coder:3b",
    "1.5b": "qwen2.5-coder:1.5b",
    "cloud": "default-cloud",
    "local": "default-local",
}

_CLOUD_MODEL_PREFIXES: tuple[str, ...] = ("gemini", "gpt-", "claude", "o1", "o3")
_CLOUD_PROVIDERS: frozenset[str] = frozenset({"gemini", "openai", "anthropic"})

TOOL_CALLING_OVERRIDES: dict[str, Literal["native", "unreliable", "none"]] = {}
"""Runtime overrides set by the 7.14 tool-call self-test (never persisted here)."""


def apply_tool_calling_override(
    preset_name: str, value: Literal["native", "unreliable", "none"]
) -> None:
    """Record a tool-calling override for one preset name."""
    TOOL_CALLING_OVERRIDES[preset_name] = value


def _with_override(preset: ModelPreset) -> ModelPreset:
    """Return the preset with any self-test override applied."""
    override = TOOL_CALLING_OVERRIDES.get(preset.name)
    if override is None or override == preset.tool_calling:
        return preset
    if override in ("unreliable", "none"):
        return replace(
            preset,
            tool_calling=override,
            instruction_style="exact_diff",
            max_files_per_task=1,
        )
    return replace(preset, tool_calling=override)


def worker_tier_for_preset(
    preset: ModelPreset, *, tool_call_ok: str = ""
) -> tuple[InstructionStyle, int]:
    """Return `(instruction_style, max_files_per_task)` adjusted for self-test status."""
    status = tool_call_ok.strip().lower()
    if status in ("unreliable", "no") or preset.tool_calling in ("unreliable", "none"):
        return "exact_diff", 1
    return preset.instruction_style, max(1, int(preset.max_files_per_task))


def lookup_preset(model: str | None = None, provider: str | None = None) -> ModelPreset:
    """Look up preset by alias, exact model name, family prefix, or conservative fallback."""
    if model:
        key = model.strip().lower()
        if key in PRESET_ALIASES:
            return _with_override(PRESETS[PRESET_ALIASES[key]])
        if key in PRESETS:
            return _with_override(PRESETS[key])
        # Family prefix match (e.g. 'qwen2.5-coder:7b-instruct-q4_K_M' -> 'qwen2.5-coder:7b')
        for preset_name, preset in PRESETS.items():
            if preset_name.startswith("default-"):
                continue
            if key.startswith(preset_name):
                return _with_override(preset)
        if any(key.startswith(prefix) for prefix in _CLOUD_MODEL_PREFIXES):
            return _with_override(PRESETS["default-cloud"])

    if provider:
        pname = provider.strip().lower()
        if pname in _CLOUD_PROVIDERS:
            return _with_override(PRESETS["default-cloud"])
        if pname == "llama":
            return _with_override(PRESETS["default-llama"])

    return _with_override(PRESETS["default-local"])
