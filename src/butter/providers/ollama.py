"""Ollama provider adapter talking directly to native Ollama REST API via urllib."""

from __future__ import annotations

import json
import re
import socket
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
    ProviderUnavailable,
    ToolSpec,
    Usage,
)
from butter.providers.presets import lookup_preset


def _parse_json_lenient(raw: str) -> Any:
    """Parse JSON tool-call text, repairing invalid escapes or single-quoted dicts."""
    clean = raw.strip()
    clean = re.sub(
        r'([\"\'\b]name[\"\'\b]?\s*:\s*)([\'\"]?)([a-zA-Z_][a-zA-Z0-9_]*)([\'\"]?)',
        r'"name": "\3"',
        clean,
    )
    for candidate in (
        clean,
        re.sub(r'\\(?!["\\/bfnrtu])', r"\\\\", clean),
    ):
        try:
            return json.loads(candidate)
        except json.JSONDecodeError:
            pass
    # Only convert single quotes as a last resort (avoid corrupting ' inside "..." strings)
    single_fixed = re.sub(r"'([^']*)'", r'"\1"', clean)
    single_fixed = re.sub(r'\\(?!["\\/bfnrtu])', r"\\\\", single_fixed)
    return json.loads(single_fixed)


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
        connect_timeout: float = 10.0,
        first_token_timeout: float = 60.0,
        chunk_gap_timeout: float = 30.0,
        short_descriptions: bool | None = None,
        num_predict: int | None = None,
    ) -> None:
        self.name = "ollama"
        self.model = model
        self.base_url = base_url.rstrip("/")
        self.num_ctx = num_ctx
        self.temperature = temperature
        self.keep_alive = keep_alive
        self.timeout = timeout
        self.connect_timeout = connect_timeout
        self.first_token_timeout = first_token_timeout
        self.chunk_gap_timeout = chunk_gap_timeout
        self.num_predict: int | None = (
            num_predict if num_predict is not None else (1536 if self.num_ctx <= 6144 else None)
        )
        self.short_descriptions = (
            short_descriptions
            if short_descriptions is not None
            else lookup_preset(model, "ollama").short_descriptions
        )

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
                formatted.append(t.to_ollama_tool(compact=self.short_descriptions))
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
        on_stage: Callable[[str], None] | None = None,
    ) -> ChatResponse:
        """Call Ollama /api/chat with streaming and return normalized ChatResponse."""
        streamed_any = False

        def _wrapped_on_delta(chunk: str) -> None:
            nonlocal streamed_any
            if chunk.strip():
                streamed_any = True
            if on_delta is not None:
                on_delta(chunk)

        resp = self._chat_once(
            messages=messages,
            tools=tools,
            on_delta=_wrapped_on_delta if on_delta is not None else None,
            cancel=cancel,
            on_stage=on_stage,
            num_predict=self.num_predict,
        )
        trimmed = resp.message.content.lstrip()
        looks_like_cutoff_tool = (
            bool(resp.message.tool_calls)
            or not trimmed
            or trimmed.startswith("{")
            or '"arguments"' in resp.message.content
            or trimmed.startswith("```json")
        )
        if (
            resp.finish_reason == "length"
            and self.num_predict is not None
            and bool(tools)
            and looks_like_cutoff_tool
        ):
            higher_cap = max(self.num_predict * 2, 3072)
            resp = self._chat_once(
                messages=messages,
                tools=tools,
                on_delta=None,
                cancel=cancel,
                on_stage=on_stage,
                num_predict=higher_cap,
            )
            if on_delta is not None and not streamed_any and resp.message.content:
                on_delta(resp.message.content)
        return resp

    def _chat_once(
        self,
        messages: list[Message],
        tools: list[ToolSpec] | None = None,
        on_delta: Callable[[str], None] | None = None,
        cancel: threading.Event | None = None,
        on_stage: Callable[[str], None] | None = None,
        num_predict: int | None = None,
    ) -> ChatResponse:
        """Execute a single Ollama /api/chat streaming request."""
        if cancel is not None and cancel.is_set():
            return ChatResponse(
                message=Message(role="assistant", content=""),
                finish_reason="cancelled",
            )

        options: dict[str, Any] = {
            "num_ctx": self.num_ctx,
            "temperature": self.temperature,
        }
        if num_predict is not None and num_predict > 0:
            options["num_predict"] = num_predict

        payload: dict[str, Any] = {
            "model": self.model,
            "messages": self._format_messages_for_ollama(messages),
            "stream": True,
            "options": options,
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

        import time as _time

        t_req_start = _time.perf_counter()
        ttfb_ms: int | None = None
        ttft_ms: int | None = None
        ollama_metrics: dict[str, Any] = {
            "num_ctx": self.num_ctx,
            "num_messages": len(messages),
            "num_tools": len(tools) if tools else 0,
            "done_reason": None,
            "load_duration": None,
            "prompt_eval_count": None,
            "prompt_eval_duration": None,
            "eval_count": None,
            "eval_duration": None,
            "total_duration": None,
        }

        full_content_parts: list[str] = []
        accumulated_tool_calls: list[ToolCall] = []
        usage: Usage | None = None
        finish_reason: str = "stop"

        try:
            if on_stage is not None:
                on_stage("reading prompt")
            req_timeout = max(self.timeout, self.first_token_timeout)
            with urllib.request.urlopen(req, timeout=req_timeout) as resp:
                raw_sock = getattr(getattr(resp, "fp", None), "raw", None)
                sock_obj = getattr(raw_sock, "_sock", None)
                has_real_sock = isinstance(sock_obj, socket.socket)
                if isinstance(sock_obj, socket.socket):
                    sock_obj.settimeout(0.5)
                last_chunk_at = t_req_start
                got_first_token = False

                def _iter_lines() -> Any:
                    if not has_real_sock:
                        for raw_item in resp:
                            yield raw_item
                        return
                    while True:
                        if cancel is not None and cancel.is_set():
                            return
                        now_t = _time.perf_counter()
                        if not got_first_token and (now_t - t_req_start) > self.first_token_timeout:
                            raise ProviderUnavailable(
                                f"Model '{self.model}' did not respond within "
                                f"{int(self.first_token_timeout)}s (first-token timeout).",
                                retryable=True,
                            )
                        if got_first_token and (now_t - last_chunk_at) > self.chunk_gap_timeout:
                            raise ProviderUnavailable(
                                f"Model '{self.model}' stalled for "
                                f"{int(self.chunk_gap_timeout)}s between chunks.",
                                retryable=True,
                            )
                        try:
                            chunk_line = resp.readline()
                        except (TimeoutError, socket.timeout):
                            continue
                        if not chunk_line:
                            return
                        yield chunk_line

                for line in _iter_lines():
                    if cancel is not None and cancel.is_set():
                        finish_reason = "cancelled"
                        break

                    decoded_line = line.decode("utf-8").strip()
                    if not decoded_line:
                        continue

                    last_chunk_at = _time.perf_counter()
                    if ttfb_ms is None:
                        ttfb_ms = int((last_chunk_at - t_req_start) * 1000)

                    chunk = json.loads(decoded_line)
                    msg_chunk = chunk.get("message", {})

                    # Accumulate text content
                    text_delta = msg_chunk.get("content", "")
                    if text_delta:
                        if ttft_ms is None:
                            ttft_ms = int((_time.perf_counter() - t_req_start) * 1000)
                        if not got_first_token:
                            got_first_token = True
                            if on_stage is not None:
                                on_stage("generating")
                        full_content_parts.append(text_delta)
                        if on_delta is not None:
                            on_delta(text_delta)

                    # Accumulate tool calls if any
                    raw_calls = msg_chunk.get("tool_calls", [])
                    if raw_calls:
                        if ttft_ms is None:
                            ttft_ms = int((_time.perf_counter() - t_req_start) * 1000)
                        if not got_first_token:
                            got_first_token = True
                            if on_stage is not None:
                                on_stage("generating")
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
                        ollama_metrics.update({
                            "done_reason": chunk.get("done_reason", finish_reason),
                            "load_duration": chunk.get("load_duration"),
                            "prompt_eval_count": prompt_eval,
                            "prompt_eval_duration": chunk.get("prompt_eval_duration"),
                            "eval_count": eval_count,
                            "eval_duration": chunk.get("eval_duration"),
                            "total_duration": chunk.get("total_duration"),
                        })
                        break

        except ProviderUnavailable:
            raise

        except urllib.error.HTTPError as e:
            if e.code == 404:
                raise OllamaModelNotFoundError(
                    f"Model '{self.model}' is not installed in Ollama. "
                    f"Run: ollama pull {self.model}"
                ) from e
            raise ProviderError(f"Ollama HTTP error ({e.code}): {e.reason}") from e

        except TimeoutError as e:
            raise ProviderUnavailable(
                f"Ollama request timed out ({self.model}): {e}"
            ) from e

        except urllib.error.URLError as e:
            if isinstance(e.reason, TimeoutError) or "timed out" in str(e.reason).lower():
                raise ProviderUnavailable(
                    f"Ollama request timed out ({self.model}): {e.reason}"
                ) from e
            raise OllamaConnectionError(
                f"Cannot reach Ollama at {self.base_url}. "
                "Start it with 'ollama serve' or open the Ollama app."
            ) from e

        except Exception as e:
            raise ProviderError(f"Unexpected error communicating with Ollama: {e}") from e

        full_content = "".join(full_content_parts)

        # Fallback text tool-call parser for small models (Part 3 Section 9.3)
        if not accumulated_tool_calls and full_content:
            fallback_calls, cleaned_text = self._extract_fallback_tool_calls(full_content)
            if fallback_calls:
                accumulated_tool_calls.extend(fallback_calls)
                full_content = cleaned_text

        ollama_metrics["ttfb_ms"] = ttfb_ms
        ollama_metrics["ttft_ms"] = ttft_ms
        ollama_metrics["total_ms"] = int((_time.perf_counter() - t_req_start) * 1000)

        return ChatResponse(
            message=Message(
                role="assistant",
                content=full_content,
                tool_calls=accumulated_tool_calls,
            ),
            usage=usage,
            finish_reason=finish_reason,
            metrics=ollama_metrics,
        )

    @staticmethod
    def _extract_fallback_tool_calls(text: str) -> tuple[list[ToolCall], str]:
        """Extract tool calls embedded in text (Part 3 Section 9.3).

        Supports both markdown code blocks (```json ... ```) and bare JSON
        objects containing a 'name' key, including nested argument dictionaries.
        Returns a tuple of (extracted_tool_calls, cleaned_text_with_json_removed).
        """
        calls: list[ToolCall] = []
        cleaned_text = text

        # 1. Search for <function_name>: name \n <arguments>: { ... }
        fn_tag_matches = list(
            re.finditer(
                r"<function_name>:\s*([a-zA-Z_][a-zA-Z0-9_]*)\s*<arguments>:\s*(\{.*?\})",
                text,
                re.DOTALL,
            )
        )
        if fn_tag_matches:
            for m in fn_tag_matches:
                fn_name = m.group(1).strip()
                raw_args = m.group(2).strip()
                args: Any
                try:
                    args = _parse_json_lenient(raw_args)
                except json.JSONDecodeError:
                    args = {}
                calls.append(
                    ToolCall(
                        id=f"text_call_{len(calls)}",
                        name=fn_name,
                        arguments=args if isinstance(args, dict) else {},
                    )
                )
            cleaned_text = re.sub(
                r"<function_name>:.*?(?=\n\n|\Z)", "", cleaned_text, flags=re.DOTALL
            ).strip()

        # 2. Search for markdown code fences
        snippets: list[str] = []
        fence_matches = list(re.finditer(r"```(?:json)?\s*(\{.*?\})\s*```", text, re.DOTALL))
        if fence_matches:
            for m in fence_matches:
                snippets.append(m.group(1))
            cleaned_text = re.sub(
                r"```(?:json)?\s*\{.*?\}\s*```", "", cleaned_text, flags=re.DOTALL
            ).strip()
        else:
            # 2. Search for balanced bare JSON objects with nested braces
            start = text.find("{")
            while start != -1:
                depth = 0
                in_string = False
                escape = False
                end = -1
                for i in range(start, len(text)):
                    c = text[i]
                    if escape:
                        escape = False
                        continue
                    if c == "\\":
                        escape = True
                        continue
                    if c == '"':
                        in_string = not in_string
                        continue
                    if not in_string:
                        if c == "{":
                            depth += 1
                        elif c == "}":
                            depth -= 1
                            if depth == 0:
                                end = i
                                break
                if end != -1:
                    candidate = text[start : end + 1]
                    if '"name"' in candidate or "'name'" in candidate:
                        snippets.append(candidate)
                        cleaned_text = (
                            cleaned_text[:start] + cleaned_text[end + 1 :]
                        ).strip()
                    start = text.find("{", end + 1)
                else:
                    break

        for idx, s in enumerate(snippets):
            try:
                data = _parse_json_lenient(s)
                if isinstance(data, dict) and "name" in data:
                    args = data.get("arguments", {})
                    if isinstance(args, str):
                        try:
                            args = _parse_json_lenient(args)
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

        return calls, cleaned_text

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
