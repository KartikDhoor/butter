"""Tiny local fake `llama-server` for Block C tests.

It serves `/health`, `/v1/models`, and streamed `/v1/chat/completions` replies.
No real model is loaded. The module also runs as a script so tests can spawn it
as a real child process and test start / health / stop / orphan cleanup:

    python tests/fake_llama_server.py --port 8123 --model x.gguf
"""

from __future__ import annotations

import argparse
import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

REPLY_MODES = ("native", "repairable", "none", "template_error", "crash")


def _sse(payload: dict[str, Any]) -> bytes:
    return f"data: {json.dumps(payload)}\n\n".encode()


class _Handler(BaseHTTPRequestHandler):
    server_version = "FakeLlamaServer/1.0"

    def log_message(self, *_args: Any) -> None:  # noqa: D102 - silence test output
        pass

    def _json(self, status: int, payload: dict[str, Any]) -> None:
        body = json.dumps(payload).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self) -> None:  # noqa: N802 - BaseHTTPRequestHandler API
        state = self.server.state  # type: ignore[attr-defined]
        if self.path.startswith("/health"):
            state["health_calls"] += 1
            delay = state.get("health_delay", 0.0)
            if delay:
                time.sleep(delay)
            if state.get("fail_health_first"):
                state["fail_health_first"] -= 1
                self._json(503, {"status": "loading"})
                return
            self._json(200, {"status": "ok"})
            return
        if self.path.startswith("/v1/models"):
            self._json(
                200,
                {"object": "list", "data": [{"id": "fake-local", "object": "model"}]},
            )
            return
        self._json(404, {"error": {"message": "not found"}})

    def do_POST(self) -> None:  # noqa: N802 - BaseHTTPRequestHandler API
        state = self.server.state  # type: ignore[attr-defined]
        length = int(self.headers.get("content-length", "0") or 0)
        raw = self.rfile.read(length)
        state["requests"].append(
            {
                "path": self.path,
                "body": json.loads(raw or b"{}"),
                "authorization": self.headers.get("authorization", ""),
            }
        )
        mode = state.get("reply_mode", "native")
        if mode == "template_error":
            self._json(
                400,
                {
                    "error": {
                        "message": "failed to apply chat template: jinja template error"
                    }
                },
            )
            return
        if mode == "crash":
            self.close_connection = True
            return
        if not self.path.startswith("/v1/chat/completions"):
            self._json(404, {"error": {"message": "not found"}})
            return

        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.end_headers()
        usage = {
            "id": "chatcmpl-fake",
            "object": "chat.completion.chunk",
            "choices": [],
            "usage": {"prompt_tokens": 11, "completion_tokens": 3, "total_tokens": 14},
        }
        if mode == "native":
            # Two fragments for one call: the provider must assemble both.
            first = {
                "id": "chatcmpl-fake",
                "object": "chat.completion.chunk",
                "choices": [
                    {
                        "index": 0,
                        "delta": {
                            "role": "assistant",
                            "tool_calls": [
                                {
                                    "index": 0,
                                    "id": "call_1",
                                    "type": "function",
                                    "function": {"name": "echo", "arguments": '{"te'},
                                }
                            ],
                        },
                    }
                ],
            }
            second = {
                "id": "chatcmpl-fake",
                "object": "chat.completion.chunk",
                "choices": [
                    {
                        "index": 0,
                        "delta": {
                            "tool_calls": [
                                {"index": 0, "function": {"arguments": 'xt": "ok"}'}}
                            ]
                        },
                        "finish_reason": "tool_calls",
                    }
                ],
            }
            self.wfile.write(_sse(first) + _sse(second))
        elif mode == "repairable":
            chunk = {
                "id": "chatcmpl-fake",
                "object": "chat.completion.chunk",
                "choices": [
                    {
                        "index": 0,
                        "delta": {
                            "content": (
                                'I will call it: {"name": "echo", '
                                '"arguments": {"text": "ok"}}'
                            )
                        },
                        "finish_reason": "stop",
                    }
                ],
            }
            self.wfile.write(_sse(chunk))
        else:
            chunk = {
                "id": "chatcmpl-fake",
                "object": "chat.completion.chunk",
                "choices": [
                    {
                        "index": 0,
                        "delta": {"content": "I cannot call tools."},
                        "finish_reason": "stop",
                    }
                ],
            }
            self.wfile.write(_sse(chunk))
        self.wfile.write(_sse(usage))
        self.wfile.write(b"data: [DONE]\n\n")
        self.wfile.flush()


class FakeLlamaServer:
    """In-process fake server with a scripted reply mode."""

    def __init__(
        self,
        reply_mode: str = "native",
        health_delay: float = 0.0,
        fail_health_first: int = 0,
    ) -> None:
        self.reply_mode = reply_mode
        self.health_delay = health_delay
        self.fail_health_first = fail_health_first
        self.server: ThreadingHTTPServer | None = None
        self.thread: threading.Thread | None = None

    def __enter__(self) -> "FakeLlamaServer":
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
        self.server.daemon_threads = True
        self.server.state = {  # type: ignore[attr-defined]
            "reply_mode": self.reply_mode,
            "health_delay": self.health_delay,
            "fail_health_first": self.fail_health_first,
            "health_calls": 0,
            "requests": [],
        }
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        return self

    def __exit__(self, *_exc: Any) -> None:
        self.stop()

    def stop(self) -> None:
        if self.server is not None:
            self.server.shutdown()
            self.server.server_close()
            self.server = None

    @property
    def port(self) -> int:
        assert self.server is not None
        return int(self.server.server_address[1])

    @property
    def base_url(self) -> str:
        return f"http://127.0.0.1:{self.port}/v1"

    def state(self) -> dict[str, Any]:
        assert self.server is not None
        return self.server.state  # type: ignore[attr-defined,no-any-return]


def main() -> None:
    """Run the fake server as a real child process (used by spawn tests)."""
    parser = argparse.ArgumentParser(add_help=False)
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, required=True)
    parser.add_argument("--exit-code", type=int, default=0)
    args, _rest = parser.parse_known_args()
    if args.exit_code:
        raise SystemExit(args.exit_code)
    server = ThreadingHTTPServer((args.host, args.port), _Handler)
    server.daemon_threads = True
    server.state = {  # type: ignore[attr-defined]
        "reply_mode": "none",
        "health_delay": 0.0,
        "fail_health_first": 0,
        "health_calls": 0,
        "requests": [],
    }
    server.serve_forever()


if __name__ == "__main__":
    main()
