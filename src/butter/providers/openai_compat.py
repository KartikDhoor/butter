"""OpenAI-compatible provider adapter (Part 2 Section 9 & Part 3 Section 11.3).

Supports streaming chat completions, multi-chunk tool-call fragment assembly,
and typed error mapping for OpenAI, Gemini, Groq, OpenRouter, and local /v1
endpoints (Ollama /v1, LM Studio, vLLM).
"""

from __future__ import annotations

import json
import threading
from collections.abc import Callable
from typing import Any
from urllib.parse import urlsplit, urlunsplit

from openai import (
    APIConnectionError,
    APIStatusError,
    APITimeoutError,
    AuthenticationError,
    BadRequestError,
    NotFoundError,
    OpenAI,
    PermissionDeniedError,
    RateLimitError,
)

from butter.core import Message, ToolCall
from butter.providers.base import (
    AuthError,
    Capabilities,
    ChatResponse,
    ContextOverflow,
    ModelNotFound,
    ProviderError,
    ProviderUnavailable,
    RateLimited,
    ToolSpec,
    Usage,
)
from butter.providers.ollama import OllamaProvider, _parse_json_lenient
from butter.providers.presets import lookup_preset


def _mask_url_credentials(url: str) -> str:
    """Mask any userinfo (user:pass@) embedded in a URL before displaying it."""
    parsed = urlsplit(url)
    if parsed.username is None and parsed.password is None:
        return url
    host = parsed.hostname or ""
    if ":" in host and not host.startswith("["):
        host = f"[{host}]"
    netloc = f"***@{host}"
    if parsed.port is not None:
        netloc = f"{netloc}:{parsed.port}"
    return urlunsplit((parsed.scheme, netloc, parsed.path, parsed.query, parsed.fragment))


def _map_openai_error(exc: Exception, base_url: str, model: str) -> ProviderError:
    """Convert an OpenAI SDK exception into a Butter typed ProviderError."""
    safe_url = _mask_url_credentials(base_url)
    if isinstance(exc, (AuthenticationError, PermissionDeniedError)):
        return AuthError(f"Authentication failed for {safe_url}: {exc}")
    if isinstance(exc, RateLimitError):
        return RateLimited(f"Rate limited by {safe_url}: {exc}")
    if isinstance(exc, NotFoundError):
        return ModelNotFound(f"Model or endpoint not found at {safe_url} (model={model}): {exc}")
    if isinstance(exc, BadRequestError):
        msg_lower = str(exc).lower()
        if any(
            kw in msg_lower
            for kw in ("context length", "maximum context", "too many tokens", "max_tokens")
        ):
            return ContextOverflow(f"Context window exceeded for {model}: {exc}")
        return ProviderError(f"Bad request to {safe_url}: {exc}")
    if isinstance(exc, (APIConnectionError, APITimeoutError)):
        return ProviderUnavailable(f"Cannot reach OpenAI-compatible endpoint {safe_url}: {exc}")
    if isinstance(exc, APIStatusError):
        status = getattr(exc, "status_code", None)
        if status in (401, 403):
            return AuthError(f"Authentication failed ({status}) for {safe_url}: {exc}")
        if status == 404:
            return ModelNotFound(f"Model '{model}' not found ({status}) at {safe_url}: {exc}")
        if status == 429:
            return RateLimited(f"Rate limited ({status}) by {safe_url}: {exc}")
        if status is not None and status >= 500:
            return ProviderUnavailable(f"Provider error ({status}) from {safe_url}: {exc}")
        return ProviderError(f"API error ({status}) from {safe_url}: {exc}")
    return ProviderError(f"Unexpected provider error from {safe_url}: {exc}")


class OpenAICompatProvider:
    """Provider adapter using the OpenAI SDK against any OpenAI-compatible /v1 endpoint."""

    def __init__(
        self,
        model: str = "qwen2.5-coder:3b",
        base_url: str = "http://localhost:11434/v1",
        api_key: str = "ollama",
        name: str = "openai",
        num_ctx: int | None = None,
        temperature: float | None = None,
        max_output: int | None = None,
        short_descriptions: bool | None = None,
        timeout: float = 120.0,
        client: Any = None,
    ) -> None:
        preset = lookup_preset(model, name)
        self.name = name
        self.model = model
        self.base_url = base_url.rstrip("/")
        self.api_key = api_key
        self.num_ctx = num_ctx if num_ctx is not None else preset.num_ctx
        self.temperature = temperature if temperature is not None else preset.temperature
        self.max_output = max_output if max_output is not None else preset.max_output
        self.short_descriptions = (
            short_descriptions if short_descriptions is not None else preset.short_descriptions
        )
        self._tool_calling = preset.tool_calling
        self.timeout = timeout
        self._client = client or OpenAI(
            base_url=self.base_url,
            api_key=self.api_key,
            timeout=self.timeout,
        )

    def _format_messages(self, messages: list[Message]) -> list[dict[str, Any]]:
        """Convert Butter Message history into OpenAI chat completions message dicts."""
        formatted: list[dict[str, Any]] = []
        for m in messages:
            if m.role == "tool":
                formatted.append(
                    {
                        "role": "tool",
                        "tool_call_id": m.tool_call_id or "tool_call_0",
                        "content": m.content,
                    }
                )
            elif m.role == "assistant" and m.tool_calls:
                formatted.append(
                    {
                        "role": "assistant",
                        "content": m.content or "",
                        "tool_calls": [
                            {
                                "id": tc.id,
                                "type": "function",
                                "function": {
                                    "name": tc.name,
                                    "arguments": json.dumps(tc.arguments),
                                },
                            }
                            for tc in m.tool_calls
                        ],
                    }
                )
            else:
                formatted.append({"role": m.role, "content": m.content})
        return formatted

    def _format_tools(self, tools: list[Any]) -> list[dict[str, Any]]:
        """Format Butter tools into OpenAI tool definitions."""
        formatted: list[dict[str, Any]] = []
        for t in tools:
            if hasattr(t, "to_ollama_tool"):
                formatted.append(t.to_ollama_tool(compact=self.short_descriptions))
            elif isinstance(t, dict):
                if "type" in t and "function" in t:
                    formatted.append(t)
                else:
                    formatted.append(
                        {
                            "type": "function",
                            "function": {
                                "name": t.get("name", ""),
                                "description": t.get("description", ""),
                                "parameters": t.get("parameters", {}),
                            },
                        }
                    )
        return formatted

    def chat(
        self,
        messages: list[Message],
        tools: list[ToolSpec] | None = None,
        on_delta: Callable[[str], None] | None = None,
        cancel: threading.Event | None = None,
    ) -> ChatResponse:
        """Stream chat completion, assemble tool-call fragments, and return ChatResponse."""
        if cancel is not None and cancel.is_set():
            return ChatResponse(
                message=Message(role="assistant", content=""),
                finish_reason="cancelled",
            )

        kwargs: dict[str, Any] = {
            "model": self.model,
            "messages": self._format_messages(messages),
            "temperature": self.temperature,
            "max_tokens": self.max_output,
            "stream": True,
            "stream_options": {"include_usage": True},
        }
        if tools:
            kwargs["tools"] = self._format_tools(tools)

        content_parts: list[str] = []
        # Map streaming tool call index -> {"id": str, "name": str, "args": list[str]}
        fragments: dict[int, dict[str, Any]] = {}
        usage: Usage | None = None
        finish_reason = "stop"

        try:
            stream = self._client.chat.completions.create(**kwargs)
            for chunk in stream:
                if cancel is not None and cancel.is_set():
                    finish_reason = "cancelled"
                    break

                raw_usage = getattr(chunk, "usage", None)
                if raw_usage is not None:
                    usage = Usage(
                        prompt_tokens=int(getattr(raw_usage, "prompt_tokens", 0) or 0),
                        completion_tokens=int(getattr(raw_usage, "completion_tokens", 0) or 0),
                        total_tokens=int(getattr(raw_usage, "total_tokens", 0) or 0),
                    )

                choices = getattr(chunk, "choices", None) or []
                if not choices:
                    continue
                choice = choices[0]
                if getattr(choice, "finish_reason", None):
                    finish_reason = str(choice.finish_reason)

                delta = getattr(choice, "delta", None)
                if delta is None:
                    continue

                text_delta = getattr(delta, "content", None)
                if isinstance(text_delta, str) and text_delta:
                    content_parts.append(text_delta)
                    if on_delta is not None:
                        on_delta(text_delta)

                delta_calls = getattr(delta, "tool_calls", None) or []
                for dc in delta_calls:
                    idx = int(getattr(dc, "index", 0) or 0)
                    slot = fragments.setdefault(
                        idx,
                        {"id": "", "name": "", "args": []},
                    )
                    dc_id = getattr(dc, "id", None)
                    if isinstance(dc_id, str) and dc_id:
                        slot["id"] = dc_id
                    fn = getattr(dc, "function", None)
                    if fn is not None:
                        fn_name = getattr(fn, "name", None)
                        if isinstance(fn_name, str) and fn_name:
                            slot["name"] += fn_name
                        fn_args = getattr(fn, "arguments", None)
                        if isinstance(fn_args, str) and fn_args:
                            slot["args"].append(fn_args)
        except Exception as exc:
            raise _map_openai_error(exc, self.base_url, self.model) from exc

        assembled_calls: list[ToolCall] = []
        for idx in sorted(fragments):
            slot = fragments[idx]
            raw_args = "".join(slot["args"]).strip()
            parsed_args: dict[str, Any] = {}
            if raw_args:
                try:
                    loaded = _parse_json_lenient(raw_args)
                    if isinstance(loaded, dict):
                        parsed_args = loaded
                except json.JSONDecodeError:
                    parsed_args = {}
            assembled_calls.append(
                ToolCall(
                    id=slot["id"] or f"openai_call_{idx}",
                    name=slot["name"],
                    arguments=parsed_args,
                )
            )

        full_text = "".join(content_parts)
        if not assembled_calls and self._tool_calling == "unreliable" and full_text:
            fb_calls, cleaned = OllamaProvider._extract_fallback_tool_calls(full_text)
            if fb_calls:
                assembled_calls = fb_calls
                full_text = cleaned

        return ChatResponse(
            message=Message(
                role="assistant",
                content=full_text,
                tool_calls=assembled_calls,
            ),
            usage=usage,
            finish_reason=finish_reason,
        )

    def list_models(self) -> list[str]:
        """List model identifiers from the OpenAI-compatible /models endpoint."""
        try:
            resp = self._client.models.list()
            return [m.id for m in resp.data if getattr(m, "id", None)]
        except Exception as exc:
            raise _map_openai_error(exc, self.base_url, self.model) from exc

    def capabilities(self) -> Capabilities:
        """Return provider capabilities based on the resolved preset."""
        return Capabilities(
            tool_calling=self._tool_calling,
            streaming=True,
            max_context=self.num_ctx,
            supports_system_role=True,
        )
