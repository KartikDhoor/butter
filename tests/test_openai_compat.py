"""Tests for OpenAICompatProvider: streaming, fragment assembly, typed errors (Session 3.9)."""

from __future__ import annotations

import threading
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
from openai import (
    APIConnectionError,
    APIStatusError,
    AuthenticationError,
    BadRequestError,
    NotFoundError,
    RateLimitError,
)

from butter.core import Message, ToolCall
from butter.providers import (
    AuthError,
    ContextOverflow,
    ModelNotFound,
    OpenAICompatProvider,
    ProviderUnavailable,
    RateLimited,
)
from butter.tools import create_default_registry


class _FakeStreamClient:
    """Minimal mock mimicking openai.OpenAI().chat.completions.create(stream=True)."""

    def __init__(self, chunks: list[Any] | None = None, error: Exception | None = None) -> None:
        self._chunks = chunks or []
        self._error = error
        self.last_kwargs: dict[str, Any] = {}
        self.chat = SimpleNamespace(completions=SimpleNamespace(create=self._create))

    def _create(self, **kwargs: Any) -> Any:
        self.last_kwargs = kwargs
        if self._error is not None:
            raise self._error
        return iter(self._chunks)


def _chunk(
    content: str | None = None,
    tool_calls: list[Any] | None = None,
    finish_reason: str | None = None,
    usage: Any = None,
) -> Any:
    delta = SimpleNamespace(content=content, tool_calls=tool_calls)
    choice = SimpleNamespace(delta=delta, finish_reason=finish_reason)
    choices = [choice] if (content is not None or tool_calls or finish_reason) else []
    return SimpleNamespace(choices=choices, usage=usage)


def test_streaming_text_and_usage_capture() -> None:
    """Streams text deltas to on_delta and captures final Usage."""
    chunks = [
        _chunk(content="Hello "),
        _chunk(content="Butter!", finish_reason="stop"),
        _chunk(usage=SimpleNamespace(prompt_tokens=42, completion_tokens=5, total_tokens=47)),
    ]
    client = _FakeStreamClient(chunks=chunks)
    provider = OpenAICompatProvider(
        model="gpt-4o-mini",
        base_url="https://api.openai.com/v1",
        api_key="sk-test",
        client=client,
    )

    deltas: list[str] = []
    resp = provider.chat(
        messages=[Message(role="user", content="Hi")],
        on_delta=deltas.append,
    )
    assert deltas == ["Hello ", "Butter!"]
    assert resp.message.content == "Hello Butter!"
    assert resp.finish_reason == "stop"
    assert resp.usage is not None
    assert resp.usage.prompt_tokens == 42
    assert resp.usage.completion_tokens == 5
    assert resp.usage.total_tokens == 47
    assert provider.capabilities().tool_calling == "native"


def test_streaming_tool_call_fragment_assembly(tmp_path: Path) -> None:
    """Assembles multi-chunk tool-call argument fragments per call index."""
    chunks = [
        _chunk(
            tool_calls=[
                SimpleNamespace(
                    index=0,
                    id="call_abc",
                    function=SimpleNamespace(name="read_file", arguments='{"path": '),
                ),
                SimpleNamespace(
                    index=1,
                    id="call_def",
                    function=SimpleNamespace(name="list_files", arguments='{"path":'),
                ),
            ]
        ),
        _chunk(
            tool_calls=[
                SimpleNamespace(
                    index=0,
                    id=None,
                    function=SimpleNamespace(name=None, arguments='"app.py"}'),
                ),
                SimpleNamespace(
                    index=1,
                    id=None,
                    function=SimpleNamespace(name=None, arguments=' "."}'),
                ),
            ],
            finish_reason="tool_calls",
        ),
    ]
    client = _FakeStreamClient(chunks=chunks)
    provider = OpenAICompatProvider(model="qwen2.5-coder:3b", client=client)
    tools = create_default_registry(root=tmp_path).list_tools()

    resp = provider.chat(
        messages=[
            Message(role="system", content="sys"),
            Message(role="user", content="check"),
            Message(
                role="assistant",
                content="",
                tool_calls=[ToolCall(id="prev", name="list_files", arguments={"path": "."})],
            ),
            Message(role="tool", content="app.py", tool_call_id="prev", tool_name="list_files"),
        ],
        tools=tools,
    )
    assert len(resp.message.tool_calls) == 2
    assert resp.message.tool_calls[0] == ToolCall(
        id="call_abc", name="read_file", arguments={"path": "app.py"}
    )
    assert resp.message.tool_calls[1] == ToolCall(
        id="call_def", name="list_files", arguments={"path": "."}
    )
    assert client.last_kwargs["stream"] is True


def test_streaming_cancellation() -> None:
    """Pre-set or mid-stream cancel returns finish_reason='cancelled'."""
    client = _FakeStreamClient(chunks=[_chunk(content="first"), _chunk(content="second")])
    provider = OpenAICompatProvider(model="qwen2.5-coder:3b", client=client)

    cancel = threading.Event()
    cancel.set()
    resp = provider.chat(messages=[Message(role="user", content="hi")], cancel=cancel)
    assert resp.finish_reason == "cancelled"


def test_typed_error_mapping() -> None:
    """OpenAI SDK errors map cleanly to Butter's typed ProviderError hierarchy."""
    req = httpx.Request("POST", "http://localhost:11434/v1/chat/completions")

    def _resp(status: int) -> httpx.Response:
        return httpx.Response(status_code=status, request=req)

    cases: list[tuple[Exception, type[Exception]]] = [
        (AuthenticationError("bad key", response=_resp(401), body=None), AuthError),
        (RateLimitError("slow down", response=_resp(429), body=None), RateLimited),
        (NotFoundError("no model", response=_resp(404), body=None), ModelNotFound),
        (
            BadRequestError("maximum context length exceeded", response=_resp(400), body=None),
            ContextOverflow,
        ),
        (APIConnectionError(message="refused", request=req), ProviderUnavailable),
        (APIStatusError("server down", response=_resp(503), body=None), ProviderUnavailable),
    ]

    for sdk_err, expected_cls in cases:
        provider = OpenAICompatProvider(
            model="qwen2.5-coder:3b",
            client=_FakeStreamClient(error=sdk_err),
        )
        with pytest.raises(expected_cls):
            provider.chat(messages=[Message(role="user", content="hi")])


def test_main_wires_openai_provider_and_base_url(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """cli.main() --provider openai --base-url configures OpenAICompatProvider."""
    from butter import cli as cli_mod

    inputs = iter(["/config", "exit"])
    monkeypatch.setattr("builtins.input", lambda _prompt="": next(inputs))
    rc = cli_mod.main(
        [
            "--workspace",
            str(tmp_path),
            "--provider",
            "openai",
            "--base-url",
            "http://127.0.0.1:11434/v1",
            "--model",
            "qwen2.5-coder:3b",
            "chat",
        ]
    )
    assert rc == 0
    out = capsys.readouterr().out
    assert "provider " in out
    assert "openai" in out
    assert "flag" in out


def test_list_models_returns_ids_and_maps_errors() -> None:
    """list_models() returns model IDs and maps API errors to typed ProviderError."""
    client = SimpleNamespace(
        models=SimpleNamespace(
            list=lambda: SimpleNamespace(
                data=[SimpleNamespace(id="m1"), SimpleNamespace(id="m2")]
            )
        )
    )
    provider = OpenAICompatProvider(model="m1", base_url="http://localhost:11434/v1", client=client)
    assert provider.list_models() == ["m1", "m2"]

    def _fail() -> Any:
        req = httpx.Request("GET", "http://localhost:11434/v1/models")
        raise AuthenticationError(
            "bad key", response=httpx.Response(401, request=req), body=None
        )

    err_client = SimpleNamespace(models=SimpleNamespace(list=_fail))
    err_provider = OpenAICompatProvider(
        model="m1", base_url="http://localhost:11434/v1", client=err_client
    )
    with pytest.raises(AuthError):
        err_provider.list_models()


def test_api_key_and_url_credentials_not_leaked_in_config_or_errors(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Fake API keys and URL credentials must never appear in /config or typed errors."""
    from butter import cli as cli_mod

    fake_key = "sk-butter-test-secret-999"
    monkeypatch.setenv("OPENAI_API_KEY", fake_key)
    monkeypatch.setenv("BUTTER_API_KEY", fake_key)

    inputs = iter(["/config", "exit"])
    monkeypatch.setattr("builtins.input", lambda _prompt="": next(inputs))
    rc = cli_mod.main(
        [
            "--workspace",
            str(tmp_path),
            "--provider",
            "openai",
            "--base-url",
            "http://user:urlsecret@127.0.0.1:11434/v1",
            "--model",
            "qwen2.5-coder:3b",
            "chat",
        ]
    )
    assert rc == 0
    out = capsys.readouterr().out
    assert fake_key not in out
    assert "urlsecret" not in out

    # Typed error mapping also masks any URL userinfo credentials
    req = httpx.Request("POST", "http://127.0.0.1:11434/v1/chat/completions")
    err = AuthenticationError("invalid", response=httpx.Response(401, request=req), body=None)
    provider = OpenAICompatProvider(
        model="qwen2.5-coder:3b",
        base_url="http://user:urlsecret@127.0.0.1:11434/v1",
        api_key=fake_key,
        client=SimpleNamespace(
            chat=SimpleNamespace(
                completions=SimpleNamespace(create=lambda **_kw: (_ for _ in ()).throw(err))
            )
        ),
    )
    with pytest.raises(AuthError) as exc_info:
        provider.chat(messages=[Message(role="user", content="hi")])
    msg = str(exc_info.value)
    assert fake_key not in msg
    assert "urlsecret" not in msg
    assert "***@127.0.0.1:11434/v1" in msg
