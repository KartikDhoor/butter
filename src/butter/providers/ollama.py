"""Ollama provider adapter talking directly to native Ollama REST API via urllib."""

from __future__ import annotations

import json
import re
import threading
import urllib.error
import urllib.request
from collections.abc import Callable
from typing import Any

from butter.core import Message, ToolCall
from butter.providers.base import (
    Capabilities,
    ChatResponse,
    ProviderError,
    ToolSpec,
    Usage,
)


class OllamaConnectionError(ProviderError):
    """Raised when Ollama is unreachable at the configured host:port."""


class OllamaModelNotFoundError(ProviderError):
    """Raised when the requested model is not installed in local Ollama."""


class OllamaProvider:
    """Native Ollama provider adapter using standard library urllib."""

    def __init__(
        self,
        model: str = "qwen2.5-coder:3b",
        base_url: str = "http://localhost:11434",
        num_ctx: int = 4096,
        temperature: float = 0.2,
        keep_alive: str = "10m",
        timeout: float = 120.0,
    ) -> None:
        self.name = "ollama"
        self.model = model
        self.base_url = base_url.rstrip("/")
        self.num_ctx = num_ctx
        self.temperature = temperature
        self.keep_alive = keep_alive
        self.timeout = timeout

    def _format_messages_for_ollama(self, messages: list[Message]) -> list[dict[str, Any]]:
        """Convert Butter Message list into Ollama chat format."""
        formatted: list[dict[str, Any]] = []
        for m in messages:
            msg_dict: dict[str, Any] = {
                "role": m.role,
                "content": m.content,
            }
            if m.tool_calls:
                msg_dict["tool_calls"] = [
                    {
                        "function": {
                            "name": tc.name,
                            "arguments": tc.arguments,
                        }
                    }
                    for tc in m.tool_calls
                ]
            formatted.append(msg_dict)
        return formatted

    def _format_tools_for_ollama(self, tools: list[Any]) -> list[dict[str, Any]]:
        """Wrap Butter tools into Ollama function definitions."""
        formatted: list[dict[str, Any]] = []
        for t in tools:
            if hasattr(t, "to_ollama_tool"):
                formatted.append(t.to_ollama_tool(compact=True))
            elif isinstance(t, dict):
                if "type" in t and "function" in t:
                    formatted.append(t)
                else:
                    formatted.append({
                        "type": "function",
                        "function": {
                            "name": t.get("name", ""),
                            "description": t.get("description", ""),
                            "parameters": t.get("parameters", {}),
                        },
                    })
        return formatted

    def chat(
        self,
        messages: list[Message],
        tools: list[ToolSpec] | None = None,
        on_delta: Callable[[str], None] | None = None,
        cancel: threading.Event | None = None,
    ) -> ChatResponse:
        """Call Ollama /api/chat with streaming and return normalized ChatResponse."""
        if cancel is not None and cancel.is_set():
            return ChatResponse(
                message=Message(role="assistant", content=""),
                finish_reason="cancelled",
            )

        payload: dict[str, Any] = {
            "model": self.model,
            "messages": self._format_messages_for_ollama(messages),
            "stream": True,
            "options": {
                "num_ctx": self.num_ctx,
                "temperature": self.temperature,
            },
            "keep_alive": self.keep_alive,
        }

        if tools:
            payload["tools"] = self._format_tools_for_ollama(tools)

        req_data = json.dumps(payload).encode("utf-8")
        req = urllib.request.Request(
            f"{self.base_url}/api/chat",
            data=req_data,
            headers={"Content-Type": "application/json"},
            method="POST",
        )

        full_content_parts: list[str] = []
        accumulated_tool_calls: list[ToolCall] = []
        usage: Usage | None = None
        finish_reason: str = "stop"

        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                for line in resp:
                    if cancel is not None and cancel.is_set():
                        finish_reason = "cancelled"
                        break

                    decoded_line = line.decode("utf-8").strip()
                    if not decoded_line:
                        continue

                    chunk = json.loads(decoded_line)
                    msg_chunk = chunk.get("message", {})

                    # Accumulate text content
                    text_delta = msg_chunk.get("content", "")
                    if text_delta:
                        full_content_parts.append(text_delta)
                        if on_delta is not None:
                            on_delta(text_delta)

                    # Accumulate tool calls if any
                    raw_calls = msg_chunk.get("tool_calls", [])
                    for idx, raw_call in enumerate(raw_calls):
                        fn = raw_call.get("function", {})
                        call_id = raw_call.get("id") or f"ollama_call_{idx}"
                        accumulated_tool_calls.append(
                            ToolCall(
                                id=call_id,
                                name=fn.get("name", ""),
                                arguments=fn.get("arguments", {}),
                            )
                        )

                    # Process final metadata chunk
                    if chunk.get("done") is True:
                        prompt_eval = chunk.get("prompt_eval_count", 0)
                        eval_count = chunk.get("eval_count", 0)
                        usage = Usage(
                            prompt_tokens=prompt_eval,
                            completion_tokens=eval_count,
                            total_tokens=prompt_eval + eval_count,
                        )
                        if chunk.get("done_reason"):
                            finish_reason = chunk.get("done_reason")

        except urllib.error.HTTPError as e:
            if e.code == 404:
                raise OllamaModelNotFoundError(
                    f"Model '{self.model}' is not installed in Ollama. "
                    f"Run: ollama pull {self.model}"
                ) from e
            raise ProviderError(f"Ollama HTTP error ({e.code}): {e.reason}") from e

        except urllib.error.URLError as e:
            raise OllamaConnectionError(
                f"Cannot reach Ollama at {self.base_url}. "
                "Start it with 'ollama serve' or open the Ollama app."
            ) from e

        except Exception as e:
            raise ProviderError(f"Unexpected error communicating with Ollama: {e}") from e

        full_content = "".join(full_content_parts)

        # Fallback text tool-call parser for small models (Part 3 Section 9.3)
        if not accumulated_tool_calls and full_content:
            fallback_calls = self._extract_fallback_tool_calls(full_content)
            if fallback_calls:
                accumulated_tool_calls.extend(fallback_calls)
                # Strip markdown JSON fences from content so small models don't echo
                cleaned_text = re.sub(
                    r"```(?:json)?\s*\{.*?\}\s*```", "", full_content, flags=re.DOTALL
                ).strip()
                full_content = cleaned_text

        return ChatResponse(
            message=Message(
                role="assistant",
                content=full_content,
                tool_calls=accumulated_tool_calls,
            ),
            usage=usage,
            finish_reason=finish_reason,
        )

    def _extract_fallback_tool_calls(self, text: str) -> list[ToolCall]:
        """Extract tool calls embedded in text (Part 3 Section 9.3)."""
        calls: list[ToolCall] = []
        snippets = re.findall(r"```(?:json)?\s*(\{.*?\})\s*```", text, re.DOTALL)
        if not snippets:
            # Try finding top-level JSON-like object with name and arguments
            raw_match = re.search(r"(\{[^{}]*[\"']?name[\"']?[^{}]*\})", text, re.DOTALL)
            if raw_match:
                snippets.append(raw_match.group(1))

        for idx, s in enumerate(snippets):
            clean = s.strip()
            # Repair unquoted name values (e.g. "name": list_files)
            clean = re.sub(
                r'([\"\'\b]name[\"\'\b]?\s*:\s*)([\'\"]?)([a-zA-Z_][a-zA-Z0-9_]*)([\'\"]?)',
                r'"name": "\3"',
                clean,
            )
            # Repair single quotes to double quotes if needed
            clean = re.sub(r"'([^']*)'", r'"\1"', clean)
            try:
                data = json.loads(clean)
                if isinstance(data, dict) and "name" in data:
                    args = data.get("arguments", {})
                    if isinstance(args, str):
                        try:
                            args = json.loads(args)
                        except json.JSONDecodeError:
                            args = {}
                    calls.append(
                        ToolCall(
                            id=f"text_call_{idx}",
                            name=str(data["name"]),
                            arguments=args if isinstance(args, dict) else {},
                        )
                    )
            except json.JSONDecodeError:
                continue
        return calls

    def list_models(self) -> list[str]:
        """Query Ollama /api/tags and return available model names."""
        req = urllib.request.Request(f"{self.base_url}/api/tags", method="GET")
        try:
            with urllib.request.urlopen(req, timeout=10.0) as resp:
                data = json.loads(resp.read().decode("utf-8"))
                models = data.get("models", [])
                return [m.get("name", "") for m in models if m.get("name")]
        except urllib.error.URLError as e:
            raise OllamaConnectionError(
                f"Cannot reach Ollama at {self.base_url} to list models."
            ) from e

    def capabilities(self) -> Capabilities:
        """Return Ollama capabilities."""
        return Capabilities(
            tool_calling="native",
            streaming=True,
            max_context=self.num_ctx,
            supports_system_role=True,
        )
