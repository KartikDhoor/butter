"""Session audit logger writing JSONL + human-readable logs with key masking.

Per Part 2 Section 15 (Feature F12) and Part 3 Section 13:
- Writes `<workspace>/.butter/log/<session_id>.jsonl` (machine-readable)
- Writes `<workspace>/.butter/log/<session_id>.log` (human-readable)
- Auto-creates `<workspace>/.butter/.gitignore` containing `*`
- Masks API keys, tokens, and registered secrets before any disk write.
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterable
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from butter.core import Decision, ToolResult

REDACTED = "***REDACTED***"

_SECRET_PATTERNS: tuple[re.Pattern[str], ...] = (
    # Common provider/service token prefixes
    re.compile(r"\bsk-[A-Za-z0-9_-]{8,}\b"),
    re.compile(r"\bAIza[0-9A-Za-z_-]{16,}\b"),
    re.compile(r"\bgh[pousr]_[A-Za-z0-9_]{16,}\b"),
    re.compile(r"\bAKIA[0-9A-Z]{16}\b"),
    # Bearer authorization headers
    re.compile(r"(?i)\bBearer\s+[A-Za-z0-9._-]{12,}"),
    # Key/secret/token assignments (e.g. API_KEY=xyz, token: "xyz")
    re.compile(
        r"""(?i)\b([A-Z0-9_]*(?:api[_-]?key|secret|token|password|passwd|auth_key))\s*([:=])\s*["']?([^\s"',;}\]]{4,})["']?"""
    ),
)

_SENSITIVE_FIELD_NAMES: frozenset[str] = frozenset(
    {
        "api_key",
        "apikey",
        "tavily_api_key",
        "exa_api_key",
        "secret",
        "secret_key",
        "token",
        "access_token",
        "auth_token",
        "password",
        "passwd",
        "private_key",
        "credential",
        "credentials",
    }
)


def has_secret_pattern(text: str) -> bool:
    """Return True when text contains a known key/secret pattern."""
    if not text:
        return False
    return any(pattern.search(text) for pattern in _SECRET_PATTERNS)


def mask_secrets(text: str, extra_secrets: Iterable[str] = ()) -> str:
    """Mask known API key patterns and explicit secret strings in text."""
    if not text:
        return text

    masked = text
    for secret in extra_secrets:
        if secret and len(secret) >= 4 and secret in masked:
            masked = masked.replace(secret, REDACTED)

    for idx, pattern in enumerate(_SECRET_PATTERNS):
        if idx == len(_SECRET_PATTERNS) - 1:
            masked = pattern.sub(rf"\1\2{REDACTED}", masked)
        elif idx == 4:
            masked = pattern.sub(f"Bearer {REDACTED}", masked)
        else:
            masked = pattern.sub(REDACTED, masked)

    return masked


def mask_value(value: Any, extra_secrets: Iterable[str] = ()) -> Any:
    """Recursively mask secrets inside dicts, lists, tuples, and strings."""
    secrets_tuple = tuple(extra_secrets)
    if isinstance(value, str):
        return mask_secrets(value, secrets_tuple)
    if isinstance(value, dict):
        result: dict[str, Any] = {}
        for k, v in value.items():
            key_str = str(k)
            if key_str.lower() in _SENSITIVE_FIELD_NAMES and isinstance(v, str) and v:
                result[key_str] = REDACTED
            else:
                result[key_str] = mask_value(v, secrets_tuple)
        return result
    if isinstance(value, list):
        return [mask_value(item, secrets_tuple) for item in value]
    if isinstance(value, tuple):
        return [mask_value(item, secrets_tuple) for item in value]
    return value


class AuditLogger:
    """Writes masked JSONL and human-readable session audit logs."""

    def __init__(
        self,
        workspace_root: str | Path,
        session_id: str | None = None,
        extra_secrets: Iterable[str] = (),
        result_preview_chars: int = 300,
    ) -> None:
        self.workspace_root = Path(workspace_root).resolve()
        self.butter_dir = self.workspace_root / ".butter"
        self.log_dir = self.butter_dir / "log"
        self.log_dir.mkdir(parents=True, exist_ok=True)
        self._ensure_gitignore()

        ts = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
        self.session_id = session_id or ts
        self.jsonl_path = self.log_dir / f"{self.session_id}.jsonl"
        self.log_path = self.log_dir / f"{self.session_id}.log"
        self.result_preview_chars = result_preview_chars
        self._secrets: list[str] = [s for s in extra_secrets if s]
        self._actor: str = ""
        self._task_id: str = ""
        self._unit_id: str | None = None
        self._stage: str = ""

    def set_context(
        self,
        *,
        actor: str | None = None,
        task_id: str | None = None,
        unit_id: str | None = None,
        stage: str | None = None,
    ) -> None:
        """Set default actor/task/unit/stage tags attached to subsequent events."""
        if actor is not None:
            self._actor = actor
        if task_id is not None:
            self._task_id = task_id
        if unit_id is not None:
            self._unit_id = unit_id or None
        if stage is not None:
            self._stage = stage

    def _ensure_gitignore(self) -> None:
        """Create `<workspace>/.butter/.gitignore` containing `*` if missing."""
        gitignore_path = self.butter_dir / ".gitignore"
        if not gitignore_path.exists():
            gitignore_path.write_text("*\n", encoding="utf-8")

    def register_secret(self, secret: str) -> None:
        """Register an additional literal secret string to redact from all logs."""
        if secret and secret not in self._secrets:
            self._secrets.append(secret)

    def _write_record(self, record: dict[str, Any], human_line: str) -> None:
        masked_record = mask_value(record, self._secrets)
        masked_human = mask_secrets(human_line, self._secrets)

        with self.jsonl_path.open("a", encoding="utf-8") as jf:
            jf.write(json.dumps(masked_record, ensure_ascii=False) + "\n")

        with self.log_path.open("a", encoding="utf-8") as lf:
            lf.write(masked_human + "\n")

    def log_event(
        self,
        event_type: str,
        data: dict[str, Any] | None = None,
        *,
        actor: str | None = None,
        task_id: str | None = None,
        unit_id: str | None = None,
        stage: str | None = None,
    ) -> None:
        """Log a general session event (user input, assistant reply, error, etc.)."""
        timestamp = datetime.now(timezone.utc).isoformat()
        payload = dict(data) if data else {}
        resolved_actor = actor if actor is not None else self._actor
        resolved_task = task_id if task_id is not None else self._task_id
        resolved_unit = unit_id if unit_id is not None else self._unit_id
        resolved_stage = stage if stage is not None else self._stage
        if resolved_actor and "actor" not in payload:
            payload["actor"] = resolved_actor
        if resolved_task and "task_id" not in payload:
            payload["task_id"] = resolved_task
        if resolved_unit and "unit_id" not in payload:
            payload["unit_id"] = resolved_unit
        if resolved_stage and "stage" not in payload:
            payload["stage"] = resolved_stage
        record = {"t": timestamp, "type": event_type, **payload}
        summary = mask_secrets(json.dumps(payload, ensure_ascii=False), self._secrets)
        no_trunc = ("provider_call", "provider_call_start", "tool_timing", "ollama_ps")
        if event_type not in no_trunc and len(summary) > 200:
            summary = summary[:197] + "..."
        human_line = f"[{timestamp}] {event_type.upper()}: {summary}"
        self._write_record(record, human_line)

    def log_tool_call(
        self,
        tool_name: str,
        args: dict[str, Any],
        decision: Decision | None,
        result: ToolResult,
        step: str,
        *,
        actor: str | None = None,
        task_id: str | None = None,
        unit_id: str | None = None,
        stage: str | None = None,
    ) -> None:
        """Log a tool call, its permission decision, and a truncated result summary."""
        timestamp = datetime.now(timezone.utc).isoformat()
        preview = result.output
        if len(preview) > self.result_preview_chars:
            preview = preview[: self.result_preview_chars] + "... [truncated]"

        resolved_actor = actor if actor is not None else self._actor
        resolved_task = task_id if task_id is not None else self._task_id
        resolved_unit = unit_id if unit_id is not None else self._unit_id
        resolved_stage = stage if stage is not None else self._stage
        record: dict[str, Any] = {
            "t": timestamp,
            "type": "tool_call",
            "tool": tool_name,
            "arguments": args,
            "step": step,
            "decision": decision.to_dict() if decision is not None else None,
            "ok": result.ok,
            "output_preview": preview,
            "truncated_from": result.truncated_from,
        }
        if resolved_actor:
            record["actor"] = resolved_actor
        if resolved_task:
            record["task_id"] = resolved_task
        if resolved_unit:
            record["unit_id"] = resolved_unit
        if resolved_stage:
            record["stage"] = resolved_stage

        decision_str = (
            f"allowed={decision.allowed} ({decision.reason})"
            if decision is not None
            else "decision=none"
        )
        human_line = (
            f"[{timestamp}] TOOL {tool_name} step={step} {decision_str} "
            f"ok={result.ok} args={json.dumps(mask_value(args, self._secrets))} "
            f"out={preview.replace(chr(10), ' ')}"
        )
        self._write_record(record, human_line)

    def log_failure(self, event: dict[str, Any]) -> None:
        """Append one masked failure or decision ledger event (Session 7.15)."""
        timestamp = str(event.get("ts") or datetime.now(timezone.utc).isoformat())
        payload = dict(event)
        payload["ts"] = timestamp
        record: dict[str, Any] = {
            "t": timestamp,
            "type": "failure",
            **payload,
        }
        error_class = str(payload.get("error_class", "UNKNOWN"))
        tool = str(payload.get("tool", "")) or "provider"
        kind = str(payload.get("kind", "failure"))
        human_line = (
            f"[{timestamp}] {kind.upper()} {error_class} tool={tool} "
            f"path={payload.get('path', '')} attempt={payload.get('attempt', 1)} "
            f"step={payload.get('ladder_step', '')} "
            f"recovered={payload.get('recovered', 0)}"
        )
        self._write_record(record, human_line)

    def prune_old_logs(self, keep_last: int = 30) -> int:
        """Delete oldest session log pairs beyond `keep_last`. Returns removed file count."""
        if keep_last < 1 or not self.log_dir.exists():
            return 0

        stems: dict[str, float] = {}
        for path in self.log_dir.iterdir():
            if path.is_file() and path.suffix in (".jsonl", ".log"):
                mtime = path.stat().st_mtime
                stems[path.stem] = max(stems.get(path.stem, 0.0), mtime)

        ordered = sorted(stems.items(), key=lambda item: item[1], reverse=True)
        to_remove = [stem for stem, _ in ordered[keep_last:]]
        removed = 0
        for stem in to_remove:
            for ext in (".jsonl", ".log"):
                target = self.log_dir / f"{stem}{ext}"
                if target.exists():
                    target.unlink()
                    removed += 1
        return removed
