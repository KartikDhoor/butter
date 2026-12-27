"""Tests for VRAM tuning, the tool-call self-test, and OOM fallback (Session 7.14)."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from fake_llama_server import FakeLlamaServer

from butter.cli import _tune_registered_model
from butter.core import Message, ToolCall
from butter.providers import FakeProvider, OpenAICompatProvider
from butter.providers.capability import (
    SelfTestResult,
    choose_settings,
    detect_vram_mb,
    estimate_total_layers,
    next_context_step,
    oom_fallback_steps,
    run_tool_call_self_test,
    tune_model,
)
from butter.providers.models import ModelEntry, ModelRegistry
from butter.providers.presets import TOOL_CALLING_OVERRIDES, lookup_preset

GB = 1_000_000_000


@pytest.fixture(autouse=True)
def _clear_overrides() -> Any:
    """Reset self-test preset overrides between tests."""
    TOOL_CALLING_OVERRIDES.clear()
    yield
    TOOL_CALLING_OVERRIDES.clear()


def _registry(tmp_path: Path, entry: ModelEntry) -> ModelRegistry:
    registry = ModelRegistry(path=tmp_path / "models.toml", models_dir=tmp_path / "models")
    registry.add(entry)
    return registry


def _entry(tmp_path: Path, size: int = int(4.7 * GB)) -> ModelEntry:
    path = tmp_path / "models" / "m.gguf"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"GGUF" + b"\x00" * 60)
    return ModelEntry(name="m", path=path.as_posix(), size_bytes=size, quant="Q4_K_M")


# -- VRAM detection -----------------------------------------------------------


def test_detect_vram_prefers_config_then_nvidia_smi() -> None:
    """The config value wins; nvidia-smi is only a fallback."""
    assert detect_vram_mb(4096) == (4096, "config")

    def fake_run(_argv: list[str]) -> tuple[int, str]:
        return 4096, "nvidia-smi"

    assert detect_vram_mb(0, run=fake_run) == (4096, "nvidia-smi")

    def broken(_argv: list[str]) -> tuple[int, str]:
        raise OSError("nvidia-smi is missing")

    assert detect_vram_mb(0, run=broken) == (0, "unknown")


def test_estimate_total_layers_by_model_size() -> None:
    """The layer heuristic brackets 1.5B, 3B, and 7B checkpoints."""
    assert estimate_total_layers(int(1.0 * GB)) == 28
    assert estimate_total_layers(int(2.0 * GB)) == 36
    assert estimate_total_layers(int(4.7 * GB)) == 28
    assert estimate_total_layers(int(9.0 * GB)) == 40
    assert estimate_total_layers(0) == 32


# -- settings chooser ---------------------------------------------------------


def test_choose_settings_partial_offload_for_7b_on_4gb() -> None:
    """A 7B Q4 on 4 GB keeps the 8192 context and offloads some, not all, layers."""
    settings = choose_settings(4096, int(4.7 * GB), 8192)
    assert settings.total_layers == 28
    assert settings.ctx == 8192
    assert 0 < settings.ngl < settings.total_layers
    assert settings.ngl == 20  # the conservative estimate documented in the plan


def test_choose_settings_fully_offloads_a_3b_on_4gb() -> None:
    """A 3B Q4 fits entirely on 4 GB at its 6144 context."""
    settings = choose_settings(4096, int(1.9 * GB), 6144)
    assert settings.ngl == settings.total_layers
    assert settings.ctx == 6144


def test_choose_settings_without_vram_keeps_cpu_only() -> None:
    """No detected VRAM means zero offloaded layers and the target context."""
    settings = choose_settings(0, int(4.7 * GB), 8192)
    assert settings.ngl == 0
    assert settings.ctx == 8192


def test_choose_settings_steps_context_down_when_vram_is_tiny() -> None:
    """A very small card reduces the context before giving up on offload."""
    settings = choose_settings(512, int(4.7 * GB), 8192)
    assert settings.ngl == 0
    assert settings.ctx < 8192
    assert settings.ctx >= 2048


def test_oom_fallback_steps_lower_layers_then_context() -> None:
    """Fallback order is: -4 layers, -8, -12, then one and two context steps."""
    steps = oom_fallback_steps(8192, 20)
    assert [(step.ngl, step.ctx) for step in steps[:3]] == [
        (16, 8192),
        (12, 8192),
        (8, 8192),
    ]
    assert steps[3].ctx == 6144
    assert steps[3].ngl == 20
    assert steps[4].ctx == 4096
    assert len({(step.ngl, step.ctx) for step in steps}) == len(steps)
    assert oom_fallback_steps(4096, 2)[0].ngl == 0
    assert next_context_step(6144) == 4096
    assert next_context_step(2048) == 2048


# -- tool-call self-test ------------------------------------------------------


def test_self_test_native_tool_call() -> None:
    """A well-formed tool call is classified native."""
    provider = FakeProvider(
        responses=[
            Message(
                role="assistant",
                content="",
                tool_calls=[ToolCall(id="c1", name="echo", arguments={"text": "ok"})],
            )
        ]
    )
    result = run_tool_call_self_test(provider)
    assert result.status == "native"
    assert result.template_error is False
    call = provider.recorded_calls[0]
    assert call.tools and call.tools[0]["name"] == "echo"
    assert "echo" in call.messages[-1].content


def test_self_test_repairable_text_call() -> None:
    """A tool call written as JSON text is classified repairable."""
    provider = FakeProvider(
        responses=['{"name": "echo", "arguments": {"text": "ok"}}']
    )
    assert run_tool_call_self_test(provider).status == "repairable"


def test_self_test_no_call() -> None:
    """Plain prose without a call is classified no."""
    provider = FakeProvider(responses=["I cannot call tools."])
    result = run_tool_call_self_test(provider)
    assert result.status == "no"
    assert "did not call" in result.detail


def test_self_test_template_error_points_to_jinja() -> None:
    """A template or Jinja error is reported as a template problem."""
    provider = FakeProvider(responses=[])
    result = run_tool_call_self_test(provider)
    assert result.status == "no"

    from butter.providers.base import ProviderError

    class BrokenProvider(FakeProvider):
        def chat(self, *args: Any, **kwargs: Any) -> Any:
            raise ProviderError("failed to apply chat template: jinja error")

    broken = run_tool_call_self_test(BrokenProvider(responses=[]))
    assert broken.status == "no"
    assert broken.template_error is True
    assert "--jinja" in broken.detail


@pytest.mark.parametrize(
    ("mode", "expected"),
    [
        ("native", "native"),
        ("repairable", "repairable"),
        ("none", "no"),
        ("template_error", "no"),
    ],
)
def test_self_test_against_fake_llama_server(mode: str, expected: str) -> None:
    """The self-test classifies scripted server replies end to end."""
    with FakeLlamaServer(reply_mode=mode) as server:
        provider = OpenAICompatProvider(
            model="fake-local",
            base_url=server.base_url,
            api_key="k",
            name="llama",
        )
        result = run_tool_call_self_test(provider)
        assert result.status == expected
        if mode == "template_error":
            assert result.template_error is True


# -- tune_model ---------------------------------------------------------------


def test_tune_model_probes_upward_and_writes_registry(tmp_path: Path) -> None:
    """The best working layer count is stored, and probing stops on failure."""
    entry = _entry(tmp_path)
    registry = _registry(tmp_path, entry)
    probes: list[int] = []

    def probe(settings: Any) -> bool:
        probes.append(settings.ngl)
        return settings.ngl <= 24

    result = tune_model(
        entry, registry=registry, probe=probe, vram_mb=4096, max_attempts=4
    )
    assert probes == [20, 24, 28]
    assert result.settings.ngl == 24
    assert result.settings.ctx == 8192
    assert registry.get("m").ngl == 24  # type: ignore[union-attr]
    assert registry.get("m").ctx == 8192  # type: ignore[union-attr]


def test_tune_model_probe_exception_keeps_previous_values(tmp_path: Path) -> None:
    """A probe that raises is treated as a failure, not a crash."""
    entry = _entry(tmp_path)
    registry = _registry(tmp_path, entry)

    def probe(settings: Any) -> bool:
        if settings.ngl > 20:
            raise RuntimeError("out of memory")
        return True

    result = tune_model(entry, registry=registry, probe=probe, vram_mb=4096)
    assert result.settings.ngl == 20
    assert any("out of memory" in note for note in result.notes or [])


def test_tune_model_time_limit_stops_probing(tmp_path: Path) -> None:
    """The 10-minute budget bounds the number of probes."""
    entry = _entry(tmp_path)
    registry = _registry(tmp_path, entry)
    clock_values = iter([0.0, 0.0, 1000.0, 1000.0, 1000.0])

    def clock() -> float:
        return next(clock_values, 5000.0)

    result = tune_model(
        entry,
        registry=registry,
        probe=lambda _s: True,
        vram_mb=4096,
        clock=clock,
        time_limit_s=600.0,
    )
    assert result.attempts == 1


def test_tune_model_self_test_result_is_stored_and_marks_unreliable(
    tmp_path: Path,
) -> None:
    """A failed self-test stores `no` and marks the preset unreliable."""
    entry = _entry(tmp_path)
    registry = _registry(tmp_path, entry)
    result = tune_model(
        entry,
        registry=registry,
        probe=lambda _s: True,
        vram_mb=4096,
        self_test=lambda: SelfTestResult("no", "no tool call"),
    )
    assert result.tool_call_ok == "no"
    assert registry.get("m").tool_call_ok == "no"  # type: ignore[union-attr]
    assert TOOL_CALLING_OVERRIDES["m"] == "unreliable"

    # A preset override is visible through lookup_preset for preset names.
    tune_model(
        ModelEntry(name="qwen2.5-coder:7b", path=entry.path, size_bytes=entry.size_bytes),
        registry=registry,
        probe=lambda _s: True,
        vram_mb=4096,
        self_test=lambda: SelfTestResult("no", "no tool call"),
    )
    assert lookup_preset("qwen2.5-coder:7b").tool_calling == "unreliable"


def test_tune_model_without_vram_keeps_cpu_layers(tmp_path: Path) -> None:
    """No VRAM means ngl stays 0, and the note says so."""
    entry = _entry(tmp_path)
    registry = _registry(tmp_path, entry)
    result = tune_model(entry, registry=registry, probe=lambda _s: True, vram_mb=0)
    assert result.settings.ngl == 0
    assert any("CPU" in note for note in result.notes or [])


def test_tune_command_writes_registry_with_fake_manager(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`butter model tune` starts/stops a server per probe and reports the result."""
    from butter import cli as cli_mod

    entry = _entry(tmp_path)
    registry = _registry(tmp_path, entry)
    started: list[tuple[int, int]] = []

    class FakeManager:
        warnings: list[str] = []

        def __init__(self, **_kwargs: Any) -> None:
            pass

        def start(self, _path: str, *, ctx: int = 0, ngl: int = 0) -> None:
            started.append((ctx, ngl))

        def stop(self) -> None:
            pass

        @property
        def base_url(self) -> str:
            return "http://127.0.0.1:8080/v1"

        @property
        def api_key(self) -> str:
            return "key"

    monkeypatch.setattr(cli_mod, "LlamaServerManager", FakeManager)
    monkeypatch.setattr(
        cli_mod,
        "run_tool_call_self_test",
        lambda _provider: SelfTestResult("native", "ok"),
    )
    output = tmp_path / "out.txt"
    config = SimpleNamespace(
        llama_vram_mb=4096,
        llama_binary="auto",
        llama_attach="",
    )
    with output.open("w", encoding="utf-8") as out:
        code = _tune_registered_model(
            registry.get("m"),  # type: ignore[arg-type]
            registry=registry,
            config=config,
            workspace_root=tmp_path,
            output=out,
        )
    text = output.read_text(encoding="utf-8")
    assert code == 0
    assert "VRAM 4096 MB (source: config)" in text
    assert "Tool-call self-test: native" in text
    assert "ngl=" in text and "ctx=8192" in text
    assert registry.get("m").tool_call_ok == "native"  # type: ignore[union-attr]
    assert registry.get("m").ngl > 0  # type: ignore[union-attr]
    assert started and started[-1][0] == 8192


def test_tune_command_refuses_attach_mode(tmp_path: Path) -> None:
    """Tuning needs its own server; attach mode returns 2 with a clear message."""
    entry = _entry(tmp_path)
    output = tmp_path / "out.txt"
    config = SimpleNamespace(
        llama_vram_mb=4096,
        llama_binary="auto",
        llama_attach="http://127.0.0.1:8080/v1",
    )
    with output.open("w", encoding="utf-8") as out:
        code = _tune_registered_model(
            entry,
            registry=_registry(tmp_path, entry),
            config=config,
            workspace_root=tmp_path,
            output=out,
        )
    assert code == 2
    assert "llama.attach" in output.read_text(encoding="utf-8")
