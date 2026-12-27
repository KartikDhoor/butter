"""OpenAI-compatible provider adapter (Part 2 Section 9 & Part 3 Section 11.3).

Supports streaming chat completions, multi-chunk tool-call fragment assembly,
and typed error mapping for OpenAI, Gemini, Groq, OpenRouter, and local /v1
endpoints (Ollama /v1, LM Studio, vLLM).
"""

from __future__ import annotations

import copy
import json
import threading
from collections.abc import Callable
from typing import Any
from urllib.parse import urlsplit, urlunsplit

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
from butter.session.audit import mask_secrets

OpenAI: Any = None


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


def _parse_retry_after(exc: Exception) -> float | None:
    """Read a numeric Retry-After response header (seconds) when present."""
    response = getattr(exc, "response", None)
    headers = getattr(response, "headers", None)
    if headers is None:
        return None
    try:
        raw = headers.get("retry-after")
    except Exception:
        return None
    if raw is None:
        return None
    try:
        value = float(str(raw).strip())
    except (TypeError, ValueError):
        return None
    return max(0.0, value)


def _extract_error_message(exc: Exception) -> str:
    """Extract the provider's error message body (JSON error.message) when present."""
    body = getattr(exc, "body", None)
    if isinstance(body, list) and body:
        body = body[0]
    if isinstance(body, dict):
        err = body.get("error")
        if isinstance(err, dict):
            message = err.get("message")
            if isinstance(message, str) and message:
                return message
        elif isinstance(err, str) and err:
            return err
        message = body.get("message")
        if isinstance(message, str) and message:
            return message
    elif isinstance(body, str) and body.strip():
        return body
    return str(exc)


def _is_connection_refused(exc: BaseException) -> bool:
    """Return True when the exception chain reports a refused connection."""
    parts: list[str] = []
    seen: set[int] = set()
    current: BaseException | None = exc
    while current is not None and id(current) not in seen:
        seen.add(id(current))
        parts.append(str(current).lower())
        current = current.__cause__ or current.__context__
    detail = " ".join(parts)
    return "refused" in detail or "winerror 10061" in detail or "errno 111" in detail


def _map_openai_error(
    exc: Exception, base_url: str, model: str, api_key: str = ""
) -> ProviderError:
    """Convert an OpenAI SDK exception into a Butter typed ProviderError."""
    from openai import (
        APIConnectionError,
        APIStatusError,
        APITimeoutError,
        AuthenticationError,
        BadRequestError,
        NotFoundError,
        PermissionDeniedError,
        RateLimitError,
    )

    safe_url = _mask_url_credentials(base_url)
    extra_secrets = (api_key,) if api_key else ()
    detail = mask_secrets(_extract_error_message(exc), extra_secrets=extra_secrets)
    if isinstance(exc, (AuthenticationError, PermissionDeniedError)):
        return AuthError(f"Authentication failed for {safe_url}: {detail}")
    if isinstance(exc, RateLimitError):
        return RateLimited(
            f"Rate limited by {safe_url}: {detail}",
            retry_after=_parse_retry_after(exc),
        )
    if isinstance(exc, NotFoundError):
        return ModelNotFound(f"Model or endpoint not found at {safe_url} (model={model}): {detail}")
    if isinstance(exc, BadRequestError):
        msg_lower = f"{exc} {detail}".lower()
        if any(
            kw in msg_lower
            for kw in ("api key", "api_key_invalid", "invalid api key", "valid api key")
        ):
            return AuthError(f"Authentication failed for {safe_url}: {detail}")
        if any(
            kw in msg_lower
            for kw in ("context length", "maximum context", "too many tokens", "max_tokens")
        ):
            return ContextOverflow(f"Context window exceeded for {model}: {detail}")
        return ProviderError(f"Bad request to {safe_url}: {detail}")
    if isinstance(exc, APITimeoutError):
        return ProviderUnavailable(
            f"Cannot reach OpenAI-compatible endpoint {safe_url}: {detail}",
            retryable=True,
        )
    if isinstance(exc, APIConnectionError):
        return ProviderUnavailable(
            f"Cannot reach OpenAI-compatible endpoint {safe_url}: {detail}",
            retryable=not _is_connection_refused(exc),
        )
    if isinstance(exc, APIStatusError):
        status = getattr(exc, "status_code", None)
        if status in (401, 403):
            return AuthError(f"Authentication failed ({status}) for {safe_url}: {detail}")
        if status == 404:
            return ModelNotFound(f"Model '{model}' not found ({status}) at {safe_url}: {detail}")
        if status == 429:
            return RateLimited(
                f"Rate limited ({status}) by {safe_url}: {detail}",
                retry_after=_parse_retry_after(exc),
            )
        if status is not None and status >= 500:
            return ProviderUnavailable(
                f"Provider error ({status}) from {safe_url}: {detail}",
                retry_after=_parse_retry_after(exc),
            )
        return ProviderError(f"API error ({status}) from {safe_url}: {detail}")
    return ProviderError(f"Unexpected provider error from {safe_url}: {detail}")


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
        stream: bool = True,
        http_client: Any = None,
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
        self.stream = stream
        if client is not None:
            self._client = client
        else:
            client_cls = OpenAI
            if client_cls is None:
                from openai import OpenAI as _OpenAI

                client_cls = _OpenAI
            kwargs: dict[str, Any] = {
                "base_url": self.base_url,
                "api_key": self.api_key,
                "timeout": self.timeout,
            }
            if http_client is not None:
                kwargs["http_client"] = http_client
            self._client = client_cls(**kwargs)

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
                        "tool_calls": [self._format_tool_call(tc) for tc in m.tool_calls],
                    }
                )
            else:
                formatted.append({"role": m.role, "content": m.content})
        return formatted

    @staticmethod
    def _format_tool_call(tc: ToolCall) -> dict[str, Any]:
        """Serialize one tool call, preserving provider extra_content unchanged."""
        formatted: dict[str, Any] = {
            "id": tc.id,
            "type": "function",
            "function": {
                "name": tc.name,
                "arguments": json.dumps(tc.arguments),
            },
        }
        if tc.extra_content is not None:
            formatted["extra_content"] = copy.deepcopy(tc.extra_content)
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

    def _chat_once(self, kwargs: dict[str, Any]) -> ChatResponse:
        """Issue one non-streaming completion (used for short planner calls)."""
        try:
            response = self._client.chat.completions.create(**kwargs)
        except Exception as exc:
            raise _map_openai_error(exc, self.base_url, self.model, self.api_key) from exc

        raw_usage = getattr(response, "usage", None)
        usage: Usage | None = None
        if raw_usage is not None:
            details = getattr(raw_usage, "prompt_tokens_details", None)
            cached = int(getattr(details, "cached_tokens", 0) or 0)
            usage = Usage(
                prompt_tokens=int(getattr(raw_usage, "prompt_tokens", 0) or 0),
                completion_tokens=int(getattr(raw_usage, "completion_tokens", 0) or 0),
                total_tokens=int(getattr(raw_usage, "total_tokens", 0) or 0),
                cached_tokens=max(0, cached),
            )
        choices = getattr(response, "choices", None) or []
        choice = choices[0] if choices else None
        message = getattr(choice, "message", None)
        content = getattr(message, "content", None)
        assembled_calls: list[ToolCall] = []
        for index, raw_call in enumerate(getattr(message, "tool_calls", None) or []):
            fn = getattr(raw_call, "function", None)
            raw_args = str(getattr(fn, "arguments", None) or "").strip()
            parsed_args: dict[str, Any] = {}
            if raw_args:
                try:
                    loaded = _parse_json_lenient(raw_args)
                    if isinstance(loaded, dict):
                        parsed_args = loaded
                except json.JSONDecodeError:
                    parsed_args = {}
            extra = getattr(raw_call, "extra_content", None)
            if extra is None:
                model_extra = getattr(raw_call, "model_extra", None)
                if isinstance(model_extra, dict):
                    extra = model_extra.get("extra_content")
            assembled_calls.append(
                ToolCall(
                    id=str(getattr(raw_call, "id", None) or f"openai_call_{index}"),
                    name=str(getattr(fn, "name", None) or ""),
                    arguments=parsed_args,
                    extra_content=copy.deepcopy(extra) if isinstance(extra, dict) else None,
                )
            )
        return ChatResponse(
            message=Message(
                role="assistant",
                content=content if isinstance(content, str) else "",
                tool_calls=assembled_calls,
            ),
            usage=usage,
            finish_reason=str(getattr(choice, "finish_reason", None) or "stop"),
        )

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
            "stream": self.stream,
        }
        if self.stream:
            kwargs["stream_options"] = {"include_usage": True}
        if tools:
            kwargs["tools"] = self._format_tools(tools)

        if not self.stream:
            return self._chat_once(kwargs)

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
                    details = getattr(raw_usage, "prompt_tokens_details", None)
                    cached = int(getattr(details, "cached_tokens", 0) or 0)
                    usage = Usage(
                        prompt_tokens=int(getattr(raw_usage, "prompt_tokens", 0) or 0),
                        completion_tokens=int(getattr(raw_usage, "completion_tokens", 0) or 0),
                        total_tokens=int(getattr(raw_usage, "total_tokens", 0) or 0),
                        cached_tokens=max(0, cached),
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
                        {"id": "", "name": "", "args": [], "extra_content": None},
                    )
                    dc_id = getattr(dc, "id", None)
                    if isinstance(dc_id, str) and dc_id:
                        slot["id"] = dc_id
                    extra = getattr(dc, "extra_content", None)
                    if extra is None:
                        model_extra = getattr(dc, "model_extra", None)
                        if isinstance(model_extra, dict):
                            extra = model_extra.get("extra_content")
                    if isinstance(extra, dict):
                        slot["extra_content"] = copy.deepcopy(extra)
                    fn = getattr(dc, "function", None)
                    if fn is not None:
                        fn_name = getattr(fn, "name", None)
                        if isinstance(fn_name, str) and fn_name:
                            slot["name"] += fn_name
                        fn_args = getattr(fn, "arguments", None)
                        if isinstance(fn_args, str) and fn_args:
                            slot["args"].append(fn_args)
        except Exception as exc:
            raise _map_openai_error(exc, self.base_url, self.model, self.api_key) from exc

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
                    extra_content=slot["extra_content"],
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
            raise _map_openai_error(exc, self.base_url, self.model, self.api_key) from exc

    def capabilities(self) -> Capabilities:
        """Return provider capabilities based on the resolved preset."""
        return Capabilities(
            tool_calling=self._tool_calling,
            streaming=self.stream,
            max_context=self.num_ctx,
            supports_system_role=True,
        )
