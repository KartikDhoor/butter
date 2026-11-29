"""Offline unit tests for OllamaProvider using mocked HTTP layer."""

import io
import json
import threading
import urllib.error
from unittest.mock import MagicMock, patch

import pytest

from butter.core import Message
from butter.providers import (
    OllamaConnectionError,
    OllamaModelNotFoundError,
    OllamaProvider,
    Provider,
)


def test_ollama_provider_satisfies_protocol() -> None:
    """Verify OllamaProvider implements Provider protocol."""
    provider: Provider = OllamaProvider(model="qwen2.5-coder:3b")
    assert isinstance(provider, Provider)
    assert provider.name == "ollama"
    caps = provider.capabilities()
    assert caps.tool_calling == "native"
    assert caps.streaming is True
    assert caps.max_context == 4096


def test_ollama_chat_streaming_success() -> None:
    """Verify chat parses streaming JSON lines into normalized ChatResponse."""
    chunks = [
        json.dumps({"message": {"role": "assistant", "content": "Hello "}, "done": False}) + "\n",
        json.dumps({"message": {"role": "assistant", "content": "world!"}, "done": False}) + "\n",
        json.dumps({
            "message": {"role": "assistant", "content": ""},
            "done": True,
            "prompt_eval_count": 12,
            "eval_count": 8,
        }) + "\n",
    ]
    mock_bytes = "".join(chunks).encode("utf-8")
    mock_resp = MagicMock()
    mock_resp.__enter__.return_value = io.BytesIO(mock_bytes)

    streamed_deltas: list[str] = []

    with patch("urllib.request.urlopen", return_value=mock_resp) as mock_urlopen:
        provider = OllamaProvider(model="qwen2.5-coder:3b")
        response = provider.chat(
            messages=[Message(role="user", content="Hi")],
            on_delta=lambda delta: streamed_deltas.append(delta),
        )

        assert mock_urlopen.called
        assert response.message.content == "Hello world!"
        assert response.message.role == "assistant"
        assert streamed_deltas == ["Hello ", "world!"]
        assert response.usage is not None
        assert response.usage.prompt_tokens == 12
        assert response.usage.completion_tokens == 8
        assert response.usage.total_tokens == 20


def test_ollama_chat_with_tool_calls() -> None:
    """Verify tool calls in stream are accumulated into Message.tool_calls."""
    chunks = [
        json.dumps({
            "message": {
                "role": "assistant",
                "content": "",
                "tool_calls": [
                    {
                        "function": {
                            "name": "list_files",
                            "arguments": {"path": "."},
                        }
                    }
                ],
            },
            "done": True,
            "prompt_eval_count": 15,
            "eval_count": 6,
        }) + "\n",
    ]
    mock_resp = MagicMock()
    mock_resp.__enter__.return_value = io.BytesIO("".join(chunks).encode("utf-8"))

    with patch("urllib.request.urlopen", return_value=mock_resp):
        provider = OllamaProvider(model="qwen2.5-coder:3b")
        tools = [{"name": "list_files", "description": "List dir", "parameters": {}}]
        response = provider.chat(
            messages=[Message(role="user", content="List")],
            tools=tools,
        )

        assert len(response.message.tool_calls) == 1
        tc = response.message.tool_calls[0]
        assert tc.name == "list_files"
        assert tc.arguments == {"path": "."}


def test_ollama_list_models_mocked() -> None:
    """Verify list_models extracts model names from /api/tags JSON."""
    tags_data = {
        "models": [
            {"name": "qwen2.5-coder:3b", "size": 1900000000},
            {"name": "qwen2.5-coder:7b", "size": 4700000000},
        ]
    }
    mock_resp = MagicMock()
    mock_resp.__enter__.return_value.read.return_value = json.dumps(tags_data).encode("utf-8")

    with patch("urllib.request.urlopen", return_value=mock_resp):
        provider = OllamaProvider()
        models = provider.list_models()
        assert models == ["qwen2.5-coder:3b", "qwen2.5-coder:7b"]


def test_ollama_connection_error_raises_friendly_exception() -> None:
    """Verify URLError raises OllamaConnectionError."""
    with patch("urllib.request.urlopen", side_effect=urllib.error.URLError("Connection refused")):
        provider = OllamaProvider(base_url="http://localhost:11434")
        with pytest.raises(OllamaConnectionError, match="Cannot reach Ollama at http://localhost:11434"):
            provider.chat([Message(role="user", content="Hi")])


def test_ollama_model_not_found_raises_friendly_exception() -> None:
    """Verify HTTP 404 raises OllamaModelNotFoundError with pull command."""
    http_err = urllib.error.HTTPError(
        url="http://localhost:11434/api/chat",
        code=404,
        msg="Not Found",
        hdrs=None,  # type: ignore[arg-type]
        fp=io.BytesIO(b'{"error": "model not found"}'),
    )
    with patch("urllib.request.urlopen", side_effect=http_err):
        provider = OllamaProvider(model="nonexistent-model")
        with pytest.raises(OllamaModelNotFoundError, match="ollama pull nonexistent-model"):
            provider.chat([Message(role="user", content="Hi")])


def test_ollama_cancellation_pre_set() -> None:
    """Verify pre-set cancellation returns immediately."""
    cancel = threading.Event()
    cancel.set()
    provider = OllamaProvider()
    response = provider.chat([Message(role="user", content="Hi")], cancel=cancel)
    assert response.finish_reason == "cancelled"
    assert response.message.content == ""
