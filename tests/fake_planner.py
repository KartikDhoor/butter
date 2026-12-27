"""Deterministic fake planner and fixture recorder/replayer (Session 8.16)."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

from butter.core import Message
from butter.providers.base import ChatResponse, Usage
from butter.session.audit import mask_secrets


class ReplayMismatchError(AssertionError):
    """Raised when a recorded planner fixture no longer matches the request."""


def request_hash(messages: list[Message]) -> str:
    """Return a stable SHA-256 digest of the outbound message list."""
    payload = [{"role": m.role, "content": m.content} for m in messages]
    raw = json.dumps(payload, sort_keys=True, ensure_ascii=False).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


class PlannerRecorder:
    """Records masked planner request/response pairs into fixture JSON files."""

    def __init__(self, fixture_dir: Path, *, extra_secrets: tuple[str, ...] = ()) -> None:
        self.fixture_dir = Path(fixture_dir)
        self.fixture_dir.mkdir(parents=True, exist_ok=True)
        self.extra_secrets = extra_secrets

    def record(
        self, name: str, messages: list[Message], response: ChatResponse
    ) -> Path:
        digest = request_hash(messages)
        target = self.fixture_dir / f"{name}.json"
        data = {
            "name": name,
            "request_hash": digest,
            "finish_reason": response.finish_reason,
            "content": mask_secrets(response.message.content, self.extra_secrets),
            "usage": {
                "prompt_tokens": response.usage.prompt_tokens if response.usage else 0,
                "completion_tokens": (
                    response.usage.completion_tokens if response.usage else 0
                ),
                "cached_tokens": response.usage.cached_tokens if response.usage else 0,
            },
        }
        target.write_text(json.dumps(data, indent=2), encoding="utf-8")
        return target


class PlannerReplayProvider:
    """Replays a recorded fixture when `request_hash` matches; fails on mismatch."""

    def __init__(self, fixture_path: Path, *, check_hash: bool = True) -> None:
        self.fixture = json.loads(Path(fixture_path).read_text(encoding="utf-8"))
        self.check_hash = check_hash

    def chat(self, messages: list[Message], **kwargs: Any) -> ChatResponse:
        del kwargs
        if self.check_hash:
            actual = request_hash(messages)
            expected = self.fixture.get("request_hash", "")
            if actual != expected:
                raise ReplayMismatchError(
                    f"Request hash mismatch ({actual[:12]} != {expected[:12]}); "
                    "prompt changed — regenerate fixtures."
                )
        usage_raw = self.fixture.get("usage") or {}
        return ChatResponse(
            message=Message(
                role="assistant", content=str(self.fixture.get("content", ""))
            ),
            finish_reason=str(self.fixture.get("finish_reason", "stop")),
            usage=Usage(
                prompt_tokens=int(usage_raw.get("prompt_tokens", 0)),
                completion_tokens=int(usage_raw.get("completion_tokens", 0)),
                cached_tokens=int(usage_raw.get("cached_tokens", 0)),
            ),
        )


class ScriptedFakePlannerProvider:
    """Scriptable fake planner returning responses or raising errors in sequence."""

    def __init__(self, steps: list[ChatResponse | Exception]) -> None:
        self._steps = list(steps)
        self.calls: int = 0

    def chat(self, messages: list[Message], **kwargs: Any) -> ChatResponse:
        del messages, kwargs
        self.calls += 1
        if not self._steps:
            raise RuntimeError("ScriptedFakePlannerProvider exhausted")
        step = self._steps.pop(0)
        if isinstance(step, Exception):
            raise step
        return step
