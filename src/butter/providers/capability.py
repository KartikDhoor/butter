"""VRAM tuning, tool-call self-test, and OOM fallback (Session 7.14).

Inputs are VRAM (from `nvidia-smi`, else config) and the model size from the
registry. Output is a conservative `ngl` / context pair that fits the card,
probed upward one step at a time. The tool-call self-test classifies a model as
`native`, `repairable`, or `no` before the user trusts it with a task.

Hardware measurements stay a `[HW]` check; the logic here is unit-tested with
fake VRAM numbers and a fake provider.
"""

from __future__ import annotations

import subprocess
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Literal

from butter.core import Message
from butter.providers.base import ProviderError
from butter.providers.models import ModelEntry, ModelRegistry
from butter.providers.presets import apply_tool_calling_override

MB = 1024 * 1024
BYTES_PER_LAYER_HINT = 160 * MB
DEFAULT_RESERVE_MB = 512
DEFAULT_KV_BYTES_PER_TOKEN_PER_LAYER = 1024
MIN_CONTEXT = 2048
CTX_STEPS: tuple[int, ...] = (8192, 6144, 4096, 3072, 2048)
NG_LAYER_STEP = 4
MAX_LAYER_ATTEMPTS = 3

ToolCallStatus = Literal["native", "repairable", "no"]


@dataclass(frozen=True)
class TuneSettings:
    """One candidate `ngl` / context pair for a model on this machine."""

    ngl: int
    ctx: int
    total_layers: int
    vram_mb: int
    kv_cache: str = "q8_0"
    flash_attn: bool = True


@dataclass(frozen=True)
class SelfTestResult:
    """Outcome of the dummy-tool request."""

    status: ToolCallStatus
    detail: str
    template_error: bool = False


@dataclass
class TuneResult:
    """Outcome of `butter model tune`."""

    settings: TuneSettings
    attempts: int
    tool_call_ok: str = ""
    notes: list[str] | None = None


def detect_vram_mb(
    config_value: int = 0,
    *,
    run: Callable[[list[str]], tuple[int, str]] | None = None,
) -> tuple[int, str]:
    """Return `(vram_mb, source)` from config, then `nvidia-smi`, then unknown."""
    if config_value and config_value > 0:
        return int(config_value), "config"
    runner = run or _run_nvidia_smi
    try:
        value, source = runner(
            [
                "nvidia-smi",
                "--query-gpu=memory.total",
                "--format=csv,noheader,nounits",
            ]
        )
    except (OSError, subprocess.SubprocessError, ValueError):
        return 0, "unknown"
    if value > 0:
        return value, source
    return 0, "unknown"


def _run_nvidia_smi(argv: list[str]) -> tuple[int, str]:
    """Run `nvidia-smi` and return total VRAM in MB."""
    completed = subprocess.run(
        argv,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=10,
        check=False,
    )
    if completed.returncode != 0:
        raise OSError("nvidia-smi failed")
    first = (completed.stdout or "").strip().splitlines()[0]
    return int(float(first.strip().split()[0])), "nvidia-smi"


def estimate_total_layers(size_bytes: int) -> int:
    """Estimate the transformer layer count from the GGUF size (heuristic)."""
    if size_bytes <= 0:
        return 32
    if size_bytes <= 1.2e9:  # ~1.5B class
        return 28
    if size_bytes <= 3.5e9:  # ~3B class
        return 36
    if size_bytes <= 6.5e9:  # ~7B class
        return 28
    return 40


def _next_ctx(ctx: int) -> int:
    """Return the next smaller context step."""
    for step in CTX_STEPS:
        if step < ctx:
            return step
    return max(MIN_CONTEXT, ctx // 2)


def choose_settings(
    vram_mb: int,
    model_size_bytes: int,
    target_ctx: int,
    *,
    reserve_mb: int = DEFAULT_RESERVE_MB,
    kv_bytes_per_token_per_layer: int = DEFAULT_KV_BYTES_PER_TOKEN_PER_LAYER,
    total_layers: int | None = None,
) -> TuneSettings:
    """Pick a conservative `ngl` and context that fit `vram_mb`.

    Weights per layer are `model_size / total_layers`. KV cache uses the q8_0
    estimate. If the full context does not fit, the context steps down before
    the layer count does.
    """
    layers = total_layers or estimate_total_layers(model_size_bytes)
    weights_per_layer = max(1, model_size_bytes // max(1, layers))
    ctx = max(MIN_CONTEXT, target_ctx)
    best = TuneSettings(ngl=0, ctx=ctx, total_layers=layers, vram_mb=vram_mb)
    if vram_mb <= 0:
        return best  # CPU only; target context, no offload

    vram_bytes = vram_mb * MB
    while ctx >= MIN_CONTEXT:
        kv_total = kv_bytes_per_token_per_layer * ctx * layers
        usable = vram_bytes - reserve_mb * MB - kv_total
        if usable > 0:
            ngl = min(layers, int(usable // weights_per_layer))
            if ngl > 0:
                return TuneSettings(
                    ngl=ngl, ctx=ctx, total_layers=layers, vram_mb=vram_mb
                )
        best = TuneSettings(ngl=0, ctx=ctx, total_layers=layers, vram_mb=vram_mb)
        if ctx == MIN_CONTEXT:
            break
        ctx = _next_ctx(ctx)
    return best


def oom_fallback_steps(
    ctx: int,
    ngl: int,
    *,
    total_layers: int = 0,
    max_attempts: int = MAX_LAYER_ATTEMPTS,
) -> list[TuneSettings]:
    """Return ordered retry settings: fewer layers first, then smaller context."""
    steps: list[TuneSettings] = []
    seen: set[tuple[int, int]] = set()

    def add(step_ngl: int, step_ctx: int) -> None:
        key = (max(0, step_ngl), step_ctx)
        if key in seen:
            return
        seen.add(key)
        steps.append(
            TuneSettings(
                ngl=key[0],
                ctx=key[1],
                total_layers=total_layers or ngl,
                vram_mb=0,
            )
        )

    for attempt in range(1, max_attempts + 1):
        add(ngl - NG_LAYER_STEP * attempt, ctx)
    next_ctx = _next_ctx(ctx)
    add(ngl, next_ctx)
    add(ngl, _next_ctx(next_ctx))
    return steps


def next_context_step(ctx: int) -> int:
    """Return the next smaller context size used by the OOM fallback."""
    return _next_ctx(ctx)


def run_tool_call_self_test(
    provider: Any,
    tools: list[dict[str, Any]] | None = None,
) -> SelfTestResult:
    """Ask the model to call one dummy `echo` tool and classify the reply."""
    echo_tool = {
        "name": "echo",
        "description": "Echo back the provided text.",
        "parameters": {
            "type": "object",
            "properties": {"text": {"type": "string"}},
            "required": ["text"],
        },
    }
    prompt = (
        "Call the echo tool with text 'ok'. Do not answer in plain text. "
        "Use the tool call mechanism."
    )
    messages = [
        Message(role="system", content="You are a tool-calling test assistant."),
        Message(role="user", content=prompt),
    ]
    try:
        response = provider.chat(messages, tools=tools or [echo_tool])
    except ProviderError as exc:
        text = str(exc)
        lowered = text.lower()
        if "template" in lowered or "jinja" in lowered:
            return SelfTestResult(
                "no",
                "The model's chat template cannot call tools. Start llama-server "
                "with --jinja (or set the template option) and run the test again.",
                template_error=True,
            )
        return SelfTestResult("no", f"Provider error during the self-test: {text}")
    except Exception as exc:  # noqa: BLE001 - the self-test must never crash a session
        return SelfTestResult("no", f"Unexpected error during the self-test: {exc}")

    calls = list(response.message.tool_calls or [])
    if any(call.name == "echo" for call in calls):
        return SelfTestResult("native", "The model returned a native tool call.")

    from butter.providers.ollama import OllamaProvider

    fallback, _cleaned = OllamaProvider._extract_fallback_tool_calls(
        response.message.content or ""
    )
    if any(call.name == "echo" for call in fallback):
        return SelfTestResult(
            "repairable",
            "The model wrote a tool call in text; the repair parser accepts it.",
        )
    return SelfTestResult(
        "no",
        "The model did not call the echo tool. It may need a different chat "
        "template or a model that supports tool calling.",
    )


def apply_self_test_result(
    registry: ModelRegistry,
    model_name: str,
    preset_name: str,
    result: SelfTestResult,
) -> None:
    """Store the result in the registry and the preset override table."""
    try:
        registry.update(model_name, tool_call_ok=result.status)
    except Exception:  # noqa: BLE001 - tuning continues without the registry
        pass
    if result.status == "no":
        apply_tool_calling_override(preset_name, "unreliable")
    else:
        apply_tool_calling_override(preset_name, "native")


def tune_model(
    entry: ModelEntry,
    *,
    registry: ModelRegistry,
    probe: Callable[[TuneSettings], bool],
    vram_mb: int,
    target_ctx: int = 0,
    self_test: Callable[[], SelfTestResult] | None = None,
    max_attempts: int = 4,
    time_limit_s: float = 600.0,
    clock: Callable[[], float] = time.monotonic,
    on_status: Callable[[str], None] | None = None,
) -> TuneResult:
    """Probe upward from the conservative settings and store the best result."""
    started = clock()
    target = target_ctx or entry.ctx or 8192
    base = choose_settings(vram_mb, entry.size_bytes, target)
    best = base
    attempts = 0
    notes: list[str] = []

    def report(message: str) -> None:
        notes.append(message)
        if on_status is not None:
            on_status(message)

    if base.vram_mb <= 0:
        report("No VRAM detected; tuning keeps all layers on the CPU.")
    candidate = base
    while attempts < max_attempts and clock() - started < time_limit_s:
        attempts += 1
        if on_status is not None:
            on_status(
                f"Probing ngl={candidate.ngl}, ctx={candidate.ctx} "
                f"(attempt {attempts}/{max_attempts}) ..."
            )
        try:
            ok = probe(candidate)
        except Exception as exc:  # noqa: BLE001 - a failed probe is a data point
            report(f"Probe failed at ngl={candidate.ngl}, ctx={candidate.ctx}: {exc}")
            ok = False
        if not ok:
            report(
                f"Settings ngl={candidate.ngl}, ctx={candidate.ctx} did not work; "
                "keeping the previous values."
            )
            break
        best = candidate
        if candidate.vram_mb <= 0 or candidate.ngl >= candidate.total_layers:
            break
        candidate = TuneSettings(
            ngl=min(candidate.total_layers, candidate.ngl + NG_LAYER_STEP),
            ctx=candidate.ctx,
            total_layers=candidate.total_layers,
            vram_mb=candidate.vram_mb,
        )

    tool_call_ok = ""
    if self_test is not None:
        result = self_test()
        tool_call_ok = result.status
        report(f"Tool-call self-test: {result.status}. {result.detail}")
        apply_self_test_result(registry, entry.name, entry.name, result)
    try:
        registry.update(entry.name, ngl=best.ngl, ctx=best.ctx)
    except Exception:  # noqa: BLE001 - the result is still returned to the user
        report("Could not write the tuned values to models.toml.")
    if attempts == 0:
        report("Time limit reached before any probe ran.")
    return TuneResult(
        settings=best, attempts=attempts, tool_call_ok=tool_call_ok, notes=notes
    )
