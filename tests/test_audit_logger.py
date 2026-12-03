"""Unit tests for AuditLogger, key masking, and structured stop_task signal (Session 2.3)."""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

from butter.agent import Agent, AgentConfig
from butter.cli import build_agent
from butter.core import Decision, Message, Risk, ToolCall, ToolResult
from butter.permissions import PermissionEngine, WorkspaceGuard
from butter.providers import FakeProvider
from butter.session import REDACTED, AuditLogger, mask_secrets, mask_value
from butter.tools import Tool, ToolExecutor, ToolRegistry


class _EchoSecretTool(Tool):
    name = "echo_secret"
    description = "Echoes text for audit logging tests."
    description_short = "Echo text."
    risk = Risk.READ
    max_output_chars = 5000
    parameters = {
        "type": "object",
        "properties": {"text": {"type": "string"}, "api_key": {"type": "string"}},
        "required": ["text"],
    }

    def execute(self, args: dict[str, Any], context: Any = None) -> ToolResult:
        return ToolResult(ok=True, output=str(args["text"]))


def test_audit_logger_creates_gitignore_and_writes_jsonl_and_readable_log(
    tmp_path: Path,
) -> None:
    logger = AuditLogger(workspace_root=tmp_path, session_id="s_test", result_preview_chars=20)
    gitignore = tmp_path / ".butter" / ".gitignore"
    assert gitignore.exists()
    assert gitignore.read_text(encoding="utf-8").strip() == "*"

    logger.log_event("user", {"content": "hello world"})
    logger.log_tool_call(
        tool_name="read_file",
        args={"path": "README.md"},
        decision=Decision(allowed=True, reason="mode-default (ask)"),
        result=ToolResult(ok=True, output="A" * 50),
        step="executed",
    )

    jsonl_lines = logger.jsonl_path.read_text(encoding="utf-8").splitlines()
    assert len(jsonl_lines) == 2
    rec0 = json.loads(jsonl_lines[0])
    rec1 = json.loads(jsonl_lines[1])
    assert rec0["type"] == "user"
    assert rec1["tool"] == "read_file"
    assert rec1["output_preview"].endswith("... [truncated]")

    human_text = logger.log_path.read_text(encoding="utf-8")
    assert "USER:" in human_text
    assert "TOOL read_file" in human_text
    assert "allowed=True" in human_text


def test_key_masking_leaves_zero_planted_secrets_in_logs(tmp_path: Path) -> None:
    """Done when: Grepping logs for planted fake keys finds nothing."""
    planted_keys = [
        "sk-planted-fake-key-1234567890abcdef",
        "AIzaSyFakePlantedKey1234567890abcdef",
        "ghp_plantedFakeGitHubToken1234567890",
        "AKIAIOSFODNN7PLANTED",
        "planted-bearer-token-987654",
        "planted-env-secret-value",
        "arbitrary-planted-secret-xyz-999",
        "dict-key-secret-value",
    ]

    logger = AuditLogger(
        workspace_root=tmp_path,
        session_id="mask_test",
        extra_secrets=["arbitrary-planted-secret-xyz-999"],
    )
    logger.register_secret("arbitrary-planted-secret-xyz-999")

    # Log via log_event
    logger.log_event(
        "user",
        {
            "content": (
                f"Use {planted_keys[0]} and {planted_keys[1]} and "
                f"Bearer {planted_keys[4]} and API_KEY={planted_keys[5]}"
            ),
            "nested": (planted_keys[6],),
        },
    )

    # Log via ToolExecutor.run()
    guard = WorkspaceGuard(tmp_path)
    registry = ToolRegistry()
    registry.register(_EchoSecretTool())
    executor = ToolExecutor(
        registry=registry,
        policy=PermissionEngine(mode="ask"),
        guard=guard,
        audit_logger=logger,
    )
    executor.run(
        "echo_secret",
        {
            "text": f"{planted_keys[2]} {planted_keys[3]} {planted_keys[6]}",
            "api_key": planted_keys[7],
        },
    )

    jsonl_content = logger.jsonl_path.read_text(encoding="utf-8")
    log_content = logger.log_path.read_text(encoding="utf-8")
    combined = jsonl_content + "\n" + log_content

    for key in planted_keys:
        assert key not in combined, f"Planted secret leaked into audit logs: {key}"
    assert REDACTED in jsonl_content
    assert REDACTED in log_content


def test_mask_helpers_handle_empty_and_non_string_values() -> None:
    assert mask_secrets("") == ""
    assert mask_value(123) == 123
    assert mask_value(["sk-1234567890ab", 42]) == [REDACTED, 42]


def test_prune_old_logs_keeps_newest_sessions(tmp_path: Path) -> None:
    log_dir = tmp_path / ".butter" / "log"
    log_dir.mkdir(parents=True)
    for i in range(4):
        jf = log_dir / f"s{i}.jsonl"
        lf = log_dir / f"s{i}.log"
        jf.write_text("{}\n", encoding="utf-8")
        lf.write_text("line\n", encoding="utf-8")
        mtime = 1000.0 + i * 10.0
        os.utime(jf, (mtime, mtime))
        os.utime(lf, (mtime, mtime))

    logger = AuditLogger(workspace_root=tmp_path, session_id="s4")
    logger.log_event("init", {})
    removed = logger.prune_old_logs(keep_last=2)
    assert removed == 6  # s0, s1, s2 (2 files each)
    assert (log_dir / "s4.jsonl").exists()
    assert (log_dir / "s3.jsonl").exists()
    assert not (log_dir / "s0.jsonl").exists()
    assert logger.prune_old_logs(keep_last=0) == 0


def test_decision_stop_task_structured_signal_and_agent_halt(tmp_path: Path) -> None:
    """Agent.run halts via Decision.stop_task=True regardless of reason text."""
    d = Decision(allowed=False, reason="aborted cleanly", stop_task=True)
    roundtrip = Decision.from_dict(d.to_dict())
    assert roundtrip.stop_task is True

    engine = PermissionEngine(mode="ask")
    guard = WorkspaceGuard(tmp_path)
    registry = ToolRegistry()
    registry.register(_EchoSecretTool())

    # Custom policy returning stop_task=True without 'stop task' in reason
    class _StopPolicy:
        def decide(self, tool: Tool, args: dict[str, Any]) -> Decision:
            return Decision(allowed=False, reason="custom halt", stop_task=True)

    executor = ToolExecutor(
        registry=registry,
        policy=_StopPolicy(),  # type: ignore[arg-type]
        guard=guard,
    )
    provider = FakeProvider(
        responses=[
            Message(
                role="assistant",
                content="",
                tool_calls=[ToolCall(id="c1", name="echo_secret", arguments={"text": "hi"})],
            ),
            Message(role="assistant", content="Should never run."),
        ]
    )
    agent = Agent(
        provider=provider,
        executor=executor,
        config=AgentConfig(),
        workspace_root=tmp_path,
    )
    res = agent.run("Run")
    assert res.finish_reason == "cancelled"
    assert "Stopped by user" in res.text
    assert len(provider.recorded_calls) == 1

    # Verify PermissionEngine.record('x', ...) sets stop_task=True
    rec_x = engine.record("x", _EchoSecretTool())
    assert rec_x.stop_task is True


def test_cli_build_agent_attaches_audit_logger(tmp_path: Path) -> None:
    agent = build_agent(
        workspace_path=tmp_path,
        provider=FakeProvider(responses=["ok"]),
        prompt_fn=lambda _: "n",
    )
    assert agent.executor.audit_logger is not None
    assert (tmp_path / ".butter" / ".gitignore").exists()
