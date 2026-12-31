"""Tests for Session 3.12: mid-session switching and 429/503 retry backoff."""

from __future__ import annotations

import io
import threading
import time
from pathlib import Path
from typing import Any

import httpx
import pytest
from openai import APIStatusError, RateLimitError

from butter import cli as cli_mod
from butter.agent import AgentConfig
from butter.cli import (
    build_agent,
    handle_model_command,
    handle_preset_command,
    handle_provider_command,
    run_single_task,
)
from butter.config import load_config
from butter.core import Message, ToolCall
from butter.providers import (
    AuthError,
    ChatResponse,
    FakeProvider,
    OllamaProvider,
    OpenAICompatProvider,
    ProviderError,
    ProviderUnavailable,
    RateLimited,
    ResolvedKey,
    Usage,
)
from butter.providers.openai_compat import _map_openai_error, _parse_retry_after


class RetryThenSuccessProvider:
    """Provider that raises scripted errors before returning a final response."""

    name = "fake"
    model = "fake-model"

    def __init__(self, errors: list[Exception], text: str = "done") -> None:
        self.errors = list(errors)
        self.text = text
        self.calls = 0

    def chat(
        self,
        messages: list[Message],
        tools: list[Any] | None = None,
        on_delta: Any = None,
        cancel: threading.Event | None = None,
    ) -> ChatResponse:
        self.calls += 1
        if self.errors:
            raise self.errors.pop(0)
        return ChatResponse(
            message=Message(role="assistant", content=self.text),
            usage=Usage(prompt_tokens=5, completion_tokens=2, total_tokens=7),
        )

    def list_models(self) -> list[str]:
        return [self.model]

    def capabilities(self) -> Any:
        from butter.providers.base import Capabilities

        return Capabilities(
            tool_calling="native",
            streaming=True,
            max_context=8192,
            supports_system_role=True,
        )


# ---------------------------------------------------------------------------
# Retry/backoff through the agent loop
# ---------------------------------------------------------------------------


def test_agent_retries_429_and_503_with_visible_notices(tmp_path: Path) -> None:
    provider = RetryThenSuccessProvider(
        [RateLimited("429", retry_after=0.005), ProviderUnavailable("503")],
        text="Recovered.",
    )
    agent = build_agent(workspace_path=tmp_path, provider=provider)
    agent.config.retry_base_delay = 0.001
    agent.config.retry_max_delay = 0.01
    notices: list[str] = []
    result = agent.run("hello", on_notice=notices.append)
    assert result.finish_reason == "done"
    assert result.text == "Recovered."
    assert provider.calls == 3
    assert notices[0] == (
        "Rate limited by provider. Waiting 0.005 s (attempt 1/3)."
    )
    assert notices[1] == (
        "Provider temporarily unavailable. Waiting 0.002 s (attempt 2/3)."
    )


def test_agent_retry_backoff_is_capped_and_ignores_negative_retry_after(
    tmp_path: Path,
) -> None:
    provider = RetryThenSuccessProvider(
        [RateLimited("429", retry_after=-1.0), ProviderUnavailable("503")]
    )
    agent = build_agent(workspace_path=tmp_path, provider=provider)
    agent.config.retry_base_delay = 5.0
    agent.config.retry_max_delay = 2.0
    notices: list[str] = []
    result = agent.run("hello", on_notice=notices.append)
    assert result.finish_reason == "done"
    assert "Waiting 2 s (attempt 1/3)." in notices[0]
    assert "Waiting 2 s (attempt 2/3)." in notices[1]


def test_agent_retry_stops_after_bounded_attempts(tmp_path: Path) -> None:
    provider = RetryThenSuccessProvider(
        [ProviderUnavailable("503", retry_after=0.001) for _ in range(3)]
    )
    agent = build_agent(workspace_path=tmp_path, provider=provider)
    agent.config.retry_max_retries = 2
    with pytest.raises(ProviderUnavailable):
        agent.run("hello")
    assert provider.calls == 3


@pytest.mark.parametrize(
    "error",
    [
        AuthError("bad key (401)"),
        ProviderError("bad request (400)"),
        ProviderUnavailable("not retryable", retryable=False),
    ],
)
def test_agent_does_not_retry_non_retryable_errors(
    tmp_path: Path, error: Exception
) -> None:
    provider = RetryThenSuccessProvider([error])
    agent = build_agent(workspace_path=tmp_path, provider=provider)
    with pytest.raises(type(error)):
        agent.run("hello")
    assert provider.calls == 1


def test_agent_retry_wait_is_cancellable(tmp_path: Path) -> None:
    provider = RetryThenSuccessProvider([RateLimited("429", retry_after=5.0)])
    agent = build_agent(workspace_path=tmp_path, provider=provider)
    cancel_event = threading.Event()
    notices: list[str] = []

    def stop_soon() -> None:
        time.sleep(0.02)
        cancel_event.set()

    timer = threading.Thread(target=stop_soon)
    timer.start()
    try:
        result = agent.run(
            "hello",
            cancel_event=cancel_event,
            on_notice=notices.append,
        )
    finally:
        timer.join()
    assert result.finish_reason == "cancelled"
    assert provider.calls == 1
    assert notices and "Waiting 5 s (attempt 1/3)." in notices[0]


def test_agent_retry_without_notice_or_cancel_event(tmp_path: Path) -> None:
    provider = RetryThenSuccessProvider([RateLimited("429")])
    agent = build_agent(workspace_path=tmp_path, provider=provider)
    agent.config.retry_base_delay = 0.001
    result = agent.run("hello")
    assert result.finish_reason == "done"
    assert provider.calls == 2


def test_ctrl_c_during_retry_wait_cancels_single_task(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    provider = RetryThenSuccessProvider([RateLimited("429")])
    agent = build_agent(workspace_path=tmp_path, provider=provider)
    agent.config.retry_base_delay = 0.01

    orig_wait = threading.Event.wait

    def raise_interrupt(_self: threading.Event, timeout: float | None = None) -> bool:
        if provider.calls >= 1:
            raise KeyboardInterrupt
        return orig_wait(_self, timeout)

    monkeypatch.setattr(threading.Event, "wait", raise_interrupt)
    rc = run_single_task(agent, "hello")
    assert rc == 130
    assert provider.calls == 1
    assert "[Generation cancelled by user]" in capsys.readouterr().out


def test_openai_error_mapping_reads_retry_after_headers() -> None:
    request = httpx.Request("POST", "https://example.test/v1/chat/completions")

    def response(status: int, headers: dict[str, str] | None = None) -> httpx.Response:
        return httpx.Response(status_code=status, headers=headers, request=request)

    rate = RateLimitError(
        "slow down",
        response=response(429, {"retry-after": "3"}),
        body=None,
    )
    mapped_rate = _map_openai_error(rate, "https://example.test", "gemini-x")
    assert isinstance(mapped_rate, RateLimited)
    assert mapped_rate.retry_after == 3.0

    unavailable = APIStatusError(
        "server down",
        response=response(503, {"retry-after": "7"}),
        body=None,
    )
    mapped_503 = _map_openai_error(unavailable, "https://example.test", "gemini-x")
    assert isinstance(mapped_503, ProviderUnavailable)
    assert mapped_503.retry_after == 7.0

    unavailable_no_header = APIStatusError(
        "server down",
        response=response(503),
        body=None,
    )
    mapped_503_no_header = _map_openai_error(
        unavailable_no_header, "https://example.test", "gemini-x"
    )
    assert isinstance(mapped_503_no_header, ProviderUnavailable)
    assert mapped_503_no_header.retry_after is None
    assert _parse_retry_after(Exception("no response")) is None


# ---------------------------------------------------------------------------
# Mid-session /provider and /model switching
# ---------------------------------------------------------------------------


def test_switch_provider_and_model_preserves_history_grants_and_preset(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / "f.py").write_text("x = 1\n", encoding="utf-8")
    initial_provider = FakeProvider(
        responses=["ok"], name="ollama", model_name="qwen2.5-coder:3b"
    )
    agent = build_agent(
        workspace_path=ws,
        provider=initial_provider,
        prompt_fn=lambda _: "a",
    )
    edit_result = agent.executor.run(
        "edit_file", {"path": "f.py", "old_text": "x = 1", "new_text": "x = 2"}
    )
    assert edit_result.ok is True
    grants_before = dict(agent.executor.policy.grants)  # type: ignore[attr-defined]
    assert grants_before

    signed_call = ToolCall(
        id="c1",
        name="read_file",
        arguments={"path": "f.py"},
        extra_content={"google": {"thought_signature": "sig-1"}},
    )
    agent.messages = [
        Message(role="system", content=agent.build_system_prompt()),
        Message(role="assistant", content="", tool_calls=[signed_call]),
        Message(role="tool", content="x = 2", tool_call_id="c1", tool_name="read_file"),
    ]

    created: list[tuple[str, str, str | None]] = []

    def fake_build_provider(
        provider_name: str,
        model: str,
        base_url: str | None = None,
        audit_logger: Any = None,
        api_key_override: str | None = None,
    ) -> FakeProvider:
        provider = FakeProvider(
            responses=["ok"], name=provider_name.lower(), model_name=model
        )
        provider.model = model  # type: ignore[attr-defined]
        provider.api_key = api_key_override or "ollama"  # type: ignore[attr-defined]
        provider.base_url = base_url or "http://localhost:11434"  # type: ignore[attr-defined]
        if audit_logger is not None and api_key_override:
            audit_logger.register_secret(api_key_override)
        created.append((provider_name.lower(), model, api_key_override))
        return provider

    monkeypatch.setattr(cli_mod, "build_provider", fake_build_provider)
    monkeypatch.setattr(
        cli_mod,
        "resolve_api_key",
        lambda provider: ResolvedKey(
            provider=provider.lower(), api_key=None, source="missing"
        ),
    )
    loaded = load_config(
        workspace_root=ws,
        global_config_dir=tmp_path / "global-cfg",
        env={},
        flags={},
    )
    loaded.config.model = "qwen2.5-coder:3b"
    loaded.config.provider = "ollama"
    out = io.StringIO()

    # Gemini -> missing key prompts once, then switches.
    assert (
        handle_provider_command(
            agent,
            "gemini",
            output=out,
            input_fn=lambda _: "n",
            key_input_fn=lambda _: "planted-secret-key",
            loaded_config=loaded,
        )
        is True
    )
    assert agent.provider.name == "gemini"
    assert agent.config.preset_name == "default-cloud"
    assert agent.config.context_window_tokens == 32000
    assert agent.config.short_descriptions is False
    assert agent.executor.policy.grants == grants_before  # type: ignore[attr-defined]
    assert len(agent.messages) == 3
    assert agent.messages[1].tool_calls[0].extra_content == {
        "google": {"thought_signature": "sig-1"}
    }
    assert created[-1] == ("gemini", "gemini-3.5-flash-lite", "planted-secret-key")
    assert loaded.config.provider == "gemini"
    assert loaded.sources["provider"] == "switch (/provider)"
    assert loaded.config.model == "gemini-3.5-flash-lite"
    assert loaded.sources["model"] == "switch (/provider)"
    assert loaded.config.num_ctx == 32000
    assert loaded.sources["num_ctx"] == "preset (default-cloud)"

    # Gemini -> Ollama: history, extra_content, and grants survive.
    assert (
        handle_provider_command(
            agent, "ollama", output=out, loaded_config=loaded
        )
        is True
    )
    assert agent.provider.name == "ollama"
    assert agent.provider.model == "qwen2.5-coder:3b"
    assert agent.config.preset_name == "qwen2.5-coder:3b"
    assert agent.config.context_window_tokens == 6144
    assert agent.executor.policy.grants == grants_before  # type: ignore[attr-defined]
    assert len(agent.messages) == 3
    assert agent.messages[1].tool_calls[0].extra_content == {
        "google": {"thought_signature": "sig-1"}
    }
    assert loaded.sources["provider"] == "switch (/provider)"
    assert loaded.sources["num_ctx"] == "preset (qwen2.5-coder:3b)"

    # Ollama -> Gemini again without a stored key: the prompt can be cancelled.
    assert (
        handle_provider_command(
            agent,
            "gemini",
            output=out,
            input_fn=lambda _: "n",
            key_input_fn=lambda _: "",
            loaded_config=loaded,
        )
        is False
    )

    # /model switches preset and context window on the current provider.
    assert (
        handle_model_command(
            agent, "qwen2.5-coder:7b", output=out, loaded_config=loaded
        )
        is True
    )
    assert agent.provider.model == "qwen2.5-coder:7b"
    assert agent.config.preset_name == "qwen2.5-coder:7b"
    assert agent.config.context_window_tokens == 8192
    assert loaded.config.model == "qwen2.5-coder:7b"
    assert loaded.sources["model"] == "switch (/model)"
    assert loaded.sources["num_ctx"] == "preset (qwen2.5-coder:7b)"
    assert agent.executor.policy.grants == grants_before  # type: ignore[attr-defined]


def test_provider_and_model_command_usage_and_cancel(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    agent = build_agent(
        workspace_path=tmp_path,
        provider=FakeProvider(responses=["ok"], model_name="qwen2.5-coder:3b"),
    )

    def missing_key(provider: str) -> ResolvedKey:
        return ResolvedKey(provider=provider.lower(), api_key=None, source="missing")

    monkeypatch.setattr(cli_mod, "resolve_api_key", missing_key)
    out = io.StringIO()
    assert handle_provider_command(agent, "", output=out) is True
    assert "[provider] Active:" in out.getvalue()
    assert handle_provider_command(agent, "unknown-provider", output=out) is False
    assert "Unknown provider" in out.getvalue()
    assert handle_model_command(agent, "", output=out) is False
    assert "Usage: /model" in out.getvalue()

    out2 = io.StringIO()
    assert (
        handle_provider_command(
            agent,
            "gemini",
            output=out2,
            input_fn=lambda _: "n",
            key_input_fn=lambda _: "",
        )
        is False
    )
    assert "Switch cancelled: no API key" in out2.getvalue()
    assert agent.provider.name == "fake"


def test_provider_switch_error_masks_entered_key(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    agent = build_agent(
        workspace_path=tmp_path,
        provider=FakeProvider(responses=["ok"], model_name="qwen2.5-coder:3b"),
    )
    planted = "AIzaSUPERSECRETKEY1234567890"

    def missing_key(provider: str) -> ResolvedKey:
        return ResolvedKey(provider=provider.lower(), api_key=None, source="missing")

    def failing_build_provider(*args: Any, **kwargs: Any) -> Any:
        raise ProviderError(f"Auth failed with key {planted}")

    monkeypatch.setattr(cli_mod, "resolve_api_key", missing_key)
    monkeypatch.setattr(cli_mod, "build_provider", failing_build_provider)
    out = io.StringIO()
    assert (
        handle_provider_command(
            agent,
            "gemini",
            output=out,
            input_fn=lambda _: "n",
            key_input_fn=lambda _: planted,
        )
        is False
    )
    text = out.getvalue()
    assert "[provider] Error:" in text
    assert planted not in text
    assert agent.provider.name == "fake"


def test_provider_key_storage_prompt_defaults_to_no_and_says_plaintext(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ws = tmp_path / "ws"
    ws.mkdir()
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("USERPROFILE", str(home))
    monkeypatch.setenv("HOME", str(home))
    planted = "AIzaPLAINTEXTPROMPTKEY123456"

    def fake_build_provider(
        provider_name: str,
        model: str,
        base_url: str | None = None,
        audit_logger: Any = None,
        api_key_override: str | None = None,
    ) -> FakeProvider:
        provider = FakeProvider(responses=["ok"], name=provider_name, model_name=model)
        provider.model = model  # type: ignore[attr-defined]
        provider.api_key = api_key_override or "ollama"  # type: ignore[attr-defined]
        return provider

    agent = build_agent(
        workspace_path=ws,
        provider=FakeProvider(responses=["ok"], model_name="qwen2.5-coder:3b"),
    )
    monkeypatch.setattr(cli_mod, "build_provider", fake_build_provider)
    monkeypatch.setattr(
        cli_mod,
        "resolve_api_key",
        lambda provider: ResolvedKey(
            provider=provider.lower(), api_key=None, source="missing"
        ),
    )
    prompts: list[str] = []

    def answer(text: str) -> str:
        prompts.append(text)
        return ""

    out = io.StringIO()
    assert (
        handle_provider_command(
            agent,
            "gemini",
            output=out,
            input_fn=answer,
            key_input_fn=lambda _: planted,
        )
        is True
    )
    assert any("plaintext" in prompt and "Keyring is not used" in prompt for prompt in prompts)
    assert any("[y/N]" in prompt for prompt in prompts)
    assert not (home / ".butter" / "config.toml").exists()
    assert planted not in out.getvalue()


def test_cli_main_gemini_session_config_and_context_use_cloud_preset(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    ws = tmp_path / "ws"
    ws.mkdir()
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("USERPROFILE", str(home))
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("GEMINI_API_KEY", "AIzaPLANTEDGEMINIKEY1234567890")

    captured: list[Any] = []
    orig_build_agent = cli_mod.build_agent

    def wrapped_build_agent(**kwargs: Any) -> Any:
        agent = orig_build_agent(**kwargs)
        captured.append(agent)
        return agent

    monkeypatch.setattr(cli_mod, "build_agent", wrapped_build_agent)
    inputs = iter(["/config", "/context", "exit"])
    monkeypatch.setattr("builtins.input", lambda _prompt="": next(inputs))
    rc = cli_mod.main(
        ["--workspace", str(ws), "--new", "--provider", "gemini", "chat"]
    )
    assert rc == 0
    out = capsys.readouterr().out
    assert captured[0].provider.num_ctx == 32000
    assert captured[0].config.context_window_tokens == 32000
    num_ctx_lines = [
        line for line in out.splitlines() if line.startswith("num_ctx")
    ]
    assert any(
        "32000" in line and "preset (default-cloud)" in line for line in num_ctx_lines
    )
    assert "window=32000 tok" in out
    assert "AIzaPLANTEDGEMINIKEY1234567890" not in out


def test_cli_main_provider_key_prompt_store_and_masking(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    ws = tmp_path / "ws"
    ws.mkdir()
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("USERPROFILE", str(home))
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    planted = "AIzaSUPERSECRETPLANTEDKEY123456"

    def missing_key(provider: str) -> ResolvedKey:
        return ResolvedKey(provider=provider.lower(), api_key=None, source="missing")

    monkeypatch.setattr(cli_mod, "resolve_api_key", missing_key)
    monkeypatch.setattr("getpass.getpass", lambda _prompt="": planted)
    inputs = iter(
        ["/provider gemini", "y", "/model gemini-2.5-pro", "/config", "exit"]
    )
    monkeypatch.setattr("builtins.input", lambda _prompt="": next(inputs))
    rc = cli_mod.main(["--workspace", str(ws), "--new", "chat"])
    assert rc == 0
    captured = capsys.readouterr()
    combined = captured.out + captured.err
    assert "[provider] Switched to 'gemini'" in combined
    assert "Stored key for 'gemini'" in combined
    assert "Switched to 'gemini' (model=gemini-2.5-pro" in combined
    assert "preset (default-cloud)" in combined
    assert planted not in combined

    config_toml = home / ".butter" / "config.toml"
    assert config_toml.is_file()
    content = config_toml.read_text(encoding="utf-8")
    assert "[providers.gemini]" in content
    assert planted in content
    log_dir = ws / ".butter" / "log"
    if log_dir.exists():
        for log_file in log_dir.glob("*"):
            if log_file.is_file():
                assert planted not in log_file.read_text(
                    encoding="utf-8", errors="ignore"
                )


def test_cloud_preset_on_local_ollama_prints_warning(tmp_path: Path) -> None:
    agent = build_agent(model="qwen2.5-coder:3b", workspace_path=tmp_path)
    out = io.StringIO()
    assert handle_preset_command(agent, "cloud", output=out) is True
    text = out.getvalue()
    assert "[preset] Switched to 'default-cloud'" in text
    assert "WARNING: cloud preset sets num_ctx=32000 on local Ollama" in text
    assert "a large context uses more memory and can be slow" in text


def test_history_handoff_between_gemini_and_ollama_formats() -> None:
    signed = Message(
        role="assistant",
        content="",
        tool_calls=[
            ToolCall(
                id="c1",
                name="read_file",
                arguments={"path": "a.py"},
                extra_content={"google": {"thought_signature": "sig-1"}},
            )
        ],
    )
    unsigned = Message(
        role="assistant",
        content="",
        tool_calls=[
            ToolCall(id="c2", name="read_file", arguments={"path": "a.py"})
        ],
    )

    gemini = OpenAICompatProvider(
        model="gemini-3.5-flash-lite",
        api_key="test-key",
        client=object(),
    )
    gemini_messages = gemini._format_messages(
        [
            Message(role="user", content="hi"),
            signed,
            Message(
                role="tool",
                content="file body",
                tool_call_id="c1",
                tool_name="read_file",
            ),
        ]
    )
    assert gemini_messages[1]["tool_calls"][0]["extra_content"] == {
        "google": {"thought_signature": "sig-1"}
    }
    unsigned_formatted = gemini._format_messages([unsigned])
    assert "extra_content" not in unsigned_formatted[0]["tool_calls"][0]

    ollama = OllamaProvider(model="qwen2.5-coder:3b")
    ollama_messages = ollama._format_messages_for_ollama([signed])
    assert "extra_content" not in ollama_messages[0]["tool_calls"][0]
    assert ollama_messages[0]["tool_calls"][0]["function"]["name"] == "read_file"


def test_agent_config_retry_defaults() -> None:
    config = AgentConfig()
    assert config.retry_max_retries == 3
    assert config.retry_base_delay == 20.0
    assert config.retry_max_delay == 120.0
