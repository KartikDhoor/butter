"""Tests for Phase 8 Session 8.14: provider compatibility layer and capability probe."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest

from butter.cli import main
from butter.core import Message
from butter.planner.capability import (
    check_model_id,
    complete_with_compat,
    format_capability_table,
    load_all_capabilities,
    load_capabilities,
    probe_provider_capabilities,
    save_capabilities,
    strip_reasoning_blocks,
)
from butter.planner.outbound import OutboundSection, build_outbound
from butter.planner.provider import PlannerCallError, PlannerGateway
from butter.planner.schema import parse_plan
from butter.providers.base import AuthError, ChatResponse, RateLimited, Usage


class _CompatFakeProvider:
    def __init__(
        self,
        *,
        reject_json_mode: bool = False,
        accept_response_format: bool = True,
        responses: list[ChatResponse] | None = None,
        error: Exception | None = None,
        models: tuple[str, ...] = ("deepseek-chat", "deepseek-reasoner"),
    ) -> None:
        self.reject_json_mode = reject_json_mode
        self.accept_response_format = accept_response_format
        self._responses = list(responses or [])
        self._error = error
        self._models = models
        self.calls: list[dict] = []

    def list_models(self) -> tuple[str, ...]:
        return self._models

    def chat(self, messages: list[Message], **kwargs) -> ChatResponse:
        if not self.accept_response_format and "response_format" in kwargs:
            raise TypeError("unexpected keyword argument 'response_format'")
        self.calls.append({"messages": messages, "kwargs": kwargs})
        if self._error is not None:
            raise self._error
        if self.reject_json_mode and "response_format" in kwargs:
            raise RateLimited("json_object not supported")
        if self._responses:
            return self._responses.pop(0)
        return ChatResponse(
            message=Message(role="assistant", content='{"ok": true}'),
            finish_reason="stop",
            usage=Usage(prompt_tokens=20, completion_tokens=6, cached_tokens=4),
        )


def test_probe_json_mode_on_off_usage_missing_and_reasoning(tmp_path: Path) -> None:
    # 1. Full JSON object mode + usage + cache
    p_full = _CompatFakeProvider()
    caps = probe_provider_capabilities(
        p_full, provider_name="deepseek", model="deepseek-chat", today="2026-12-27"
    )
    assert caps.accepts_model_id is True
    assert caps.json_object_mode is True
    assert caps.json_word_satisfied is True
    assert caps.usage_fields_present is True
    assert caps.cache_hit_field_present is True
    assert caps.reasoning_default == "off"

    # 2. JSON mode rejected -> falls back to prompt-only path cleanly
    p_fallback = _CompatFakeProvider(reject_json_mode=True)
    caps_fb = probe_provider_capabilities(
        p_fallback, provider_name="openrouter", model="qwen-72b", today="2026-12-27"
    )
    assert caps_fb.accepts_model_id is True
    assert caps_fb.json_object_mode is False
    assert caps_fb.json_word_satisfied is True

    # 3. Missing usage + forced <think> reasoning block + no response_format kwarg
    p_think = _CompatFakeProvider(
        accept_response_format=False,
        responses=[
            ChatResponse(
                message=Message(
                    role="assistant",
                    content='<think>internal chain</think>{"ok": true}',
                ),
                finish_reason="stop",
                usage=None,
            )
        ],
    )
    caps_think = probe_provider_capabilities(
        p_think, provider_name="custom", model="think-model", today="2026-12-27"
    )
    assert caps_think.usage_fields_present is False
    assert caps_think.reasoning_default == "forced"
    assert caps_think.json_word_satisfied is True

    # Save & reload TOML
    toml_path = tmp_path / "planner-capabilities.toml"
    save_capabilities(caps, toml_path)
    save_capabilities(caps_fb, toml_path)
    loaded = load_capabilities("deepseek", "deepseek-chat", toml_path)
    assert loaded == caps
    all_caps = load_all_capabilities(toml_path)
    assert len(all_caps) == 2
    table = format_capability_table(all_caps)
    assert "deepseek" in table and "openrouter" in table
    assert "No capability profiles" in format_capability_table([])


def test_probe_handles_401_and_429_and_model_id_check() -> None:
    p_401 = _CompatFakeProvider(
        accept_response_format=False, error=AuthError("bad key")
    )
    caps_401 = probe_provider_capabilities(
        p_401, provider_name="gemini", model="gemini-bad", today="2026-12-27"
    )
    assert caps_401.accepts_model_id is False
    assert "bad key" in caps_401.notes

    p_429 = _CompatFakeProvider(
        accept_response_format=False, error=RateLimited("429 too many requests")
    )
    caps_429 = probe_provider_capabilities(
        p_429, provider_name="groq", model="llama-3", today="2026-12-27"
    )
    assert caps_429.accepts_model_id is False

    ok_known, sugg_known = check_model_id(p_401, configured_model="deepseek-chat")
    assert ok_known is True and sugg_known == ()
    ok_bad, sugg_bad = check_model_id(p_401, configured_model="nonexistent-model")
    assert ok_bad is False and "deepseek-chat" in sugg_bad


def test_complete_with_compat_length_retry_and_solo_fallback(tmp_path: Path) -> None:
    seen_caps: list[int] = []

    def _build(max_tok: int):
        seen_caps.append(max_tok)
        return build_outbound(
            tmp_path,
            "plan",
            "sys",
            (OutboundSection(name="u", text="plan task", trim=False),),
            max_tokens=max_tok,
        )

    # First call truncated (finish_reason="length"), retry succeeds
    p_retry = _CompatFakeProvider(
        responses=[
            ChatResponse(
                message=Message(role="assistant", content='{"task":'),
                finish_reason="length",
            ),
            ChatResponse(
                message=Message(role="assistant", content='{"task": "ok", "units": []}'),
                finish_reason="stop",
            ),
        ]
    )
    gw = PlannerGateway(p_retry, provider_name="deepseek", model="deepseek-chat")
    res = complete_with_compat(gw, _build, initial_max_tokens=512, max_tokens_cap=2048)
    assert res.finish_reason == "stop"
    assert seen_caps == [512, 1024]

    # Truncated twice -> raises PlannerCallError (solo fallback)
    p_twice = _CompatFakeProvider(
        responses=[
            ChatResponse(message=Message(role="assistant", content="{"), finish_reason="length"),
            ChatResponse(message=Message(role="assistant", content="{"), finish_reason="length"),
        ]
    )
    gw2 = PlannerGateway(p_twice, provider_name="deepseek", model="deepseek-chat")
    # Truncated at max_tokens_cap -> raises PlannerCallError
    with pytest.raises(PlannerCallError, match="max_tokens_cap"):
        complete_with_compat(gw2, _build, initial_max_tokens=2048, max_tokens_cap=2048)


def test_startup_model_check_and_capability_toml_edge_cases(
    tmp_path: Path,
) -> None:
    from butter.planner.config import PlannerConfig
    from butter.planner.runtime import PlannerRuntime

    # Unknown model id via _client.models.list()
    fake_client = SimpleNamespace(
        models=SimpleNamespace(
            list=lambda: SimpleNamespace(
                data=[SimpleNamespace(id="deepseek-chat"), SimpleNamespace(id="deepseek-reasoner")]
            )
        )
    )
    ok_client, _ = check_model_id(
        SimpleNamespace(_client=fake_client), configured_model="deepseek-chat"
    )
    assert ok_client is True
    bad_client, sugg = check_model_id(
        SimpleNamespace(_client=fake_client), configured_model="bad-model"
    )
    assert bad_client is False and "deepseek-chat" in sugg

    # Corrupt/missing TOML
    bad_toml = tmp_path / "bad.toml"
    bad_toml.write_text("not = [valid toml", encoding="utf-8")
    assert load_all_capabilities(bad_toml) == []
    assert load_capabilities("deepseek", "deepseek-chat", tmp_path / "missing.toml") is None

    # PlannerRuntime.startup_model_check()
    ws = tmp_path / "ws"
    ws.mkdir()
    rt = PlannerRuntime(
        ws,
        PlannerConfig(mode="auto", provider="ollama", model="unknown-m"),
        provider=SimpleNamespace(list_models=lambda: ("qwen2.5-coder:7b",)),
        input_fn=lambda _p: "y",
    )
    rt.grant_consent()
    rt.set_mode("auto")
    msg = rt.startup_model_check()
    assert msg is not None and "unknown-m" in msg


def test_strip_reasoning_blocks_in_parse_plan() -> None:
    raw = '<think>let me plan carefully</think>\n```json\n{"task": "x", "units": []}\n```'
    assert strip_reasoning_blocks("<think>abc</think>hi") == "hi"
    parsed = parse_plan(raw)
    assert parsed["task"] == "x"


def test_butter_planner_test_cli_command(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    ws = tmp_path / "ws"
    ws.mkdir()
    monkeypatch.setenv("BUTTER_HOME", str(tmp_path / "home"))
    rc = main(["--workspace", str(ws), "planner", "status"])
    assert rc == 0
    captured = capsys.readouterr().out
    assert "[planner] mode:" in captured
