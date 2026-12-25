"""Tool execution pipeline enforcing safety, confinement, permissions, and auditing."""

from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from butter.core import Decision, ToolCall, ToolResult, wrap_untrusted
from butter.permissions.engine import (
    NeedsAsk,
    PermissionContext,
    PermissionEngine,
    PromptChoice,
)
from butter.permissions.guard import PathEscape, WorkspaceGuard
from butter.permissions.policy import PermissionPolicy
from butter.session.audit import AuditLogger
from butter.tools.base import Tool
from butter.tools.hints import inject_error_hint
from butter.tools.registry import ToolRegistry
from butter.tools.repair import repair_tool_arguments
from butter.tools.validator import SchemaValidationError

UNTRUSTED_KINDS: dict[str, str] = {
    "fetch_url": "web page",
    "web_search": "web search result",
}

DEFAULT_PATH_KEYS = {
    "path",
    "filepath",
    "file",
    "dir",
    "directory",
    "target",
    "source",
    "dest",
    "destination",
}


def _untrusted_source(tool: Tool, args: dict[str, Any]) -> str:
    """Name the origin of an untrusted result for the wrapper header."""
    if getattr(tool, "is_mcp", False):
        server = getattr(tool, "server_name", None)
        remote = getattr(tool, "remote_name", None)
        if isinstance(server, str) and isinstance(remote, str):
            return f"mcp://{server}/{remote}"
    for key in ("url", "query"):
        value = args.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    return tool.name


@dataclass(frozen=True)
class AuditEntry:
    """An entry in the tool execution audit log."""

    tool_name: str
    arguments: dict[str, Any]
    decision: Decision | None
    result: ToolResult
    step: str
    timestamp: float


class ToolExecutor:
    """Single execution pipeline for all Butter tool calls.

    Enforces the six-step safety pipeline in strict order:
    1. VALIDATE - schema-validate arguments against tool's declared schema.
    2. CONFINE - for path-bearing arguments, resolve inside workspace root.
    3. PERMISSION - check PermissionPolicy for tool's Risk classification.
    4. EXECUTE - invoke tool execute() safely with exception handling.
    5. CAP - truncate output to tool's max_output_chars if exceeded.
    6. LOG - record complete execution context to in-memory audit log.
    """

    def __init__(
        self,
        registry: ToolRegistry,
        policy: PermissionPolicy | PermissionEngine,
        guard: WorkspaceGuard,
        prompt_fn: Callable[[NeedsAsk], PromptChoice] | None = None,
        audit_logger: AuditLogger | None = None,
    ) -> None:
        self.registry = registry
        self.policy = policy
        self.guard = guard
        self.prompt_fn = prompt_fn
        self.audit_logger = audit_logger
        self.audit_log: list[AuditEntry] = []
        self.has_untrusted_content: bool = False

    def reset_task_state(self) -> None:
        """Reset per-task state (such as untrusted-read tracking)."""
        self.has_untrusted_content = False

    def validate_step(self, tool: Tool, args: dict[str, Any]) -> None:
        """Step 1: Validate arguments against tool's parameter schema.

        Raises:
            SchemaValidationError: If arguments do not conform to schema.
        """
        tool.validate_args(args)

    def confine_step(self, tool: Tool, args: dict[str, Any]) -> None:
        """Step 2: Enforce workspace path confinement on all path-bearing arguments.

        Raises:
            PathEscape: If any path argument escapes the workspace boundary.
        """
        declared_path_keys = set(getattr(tool, "path_parameters", ()))
        candidate_keys = DEFAULT_PATH_KEYS | declared_path_keys

        for key, val in args.items():
            if key in candidate_keys:
                if isinstance(val, str):
                    self.guard.resolve_inside(val)
                elif isinstance(val, list):
                    for item in val:
                        if isinstance(item, str):
                            self.guard.resolve_inside(item)

    def permission_step(self, tool: Tool, args: dict[str, Any]) -> Decision:
        """Step 3: Consult PermissionPolicy or PermissionEngine for authorization.

        If NeedsAsk is returned and prompt_fn is configured, prompt the user
        and record their decision.

        Returns:
            Decision object containing allowed flag and reason string.
        """
        if isinstance(self.policy, PermissionEngine):
            ctx = PermissionContext(has_untrusted_content=self.has_untrusted_content)
            outcome = self.policy.decide(tool, args, ctx=ctx)
        else:
            outcome = self.policy.decide(tool, args)
        if isinstance(outcome, Decision):
            return outcome

        if self.prompt_fn is None:
            return Decision(
                allowed=False,
                reason=(
                    f"Permission required for '{tool.name}' ({tool.risk.value}), "
                    "but no interactive prompt handler is configured"
                ),
            )

        choice = self.prompt_fn(outcome)
        if isinstance(self.policy, PermissionEngine):
            return self.policy.record(choice, tool, domain=outcome.domain)
        return Decision(
            allowed=choice in ("y", "a"),
            reason=f"user-choice: {choice}",
            stop_task=(choice == "x"),
        )

    def execute_step(
        self, tool: Tool, args: dict[str, Any], context: Any = None
    ) -> ToolResult:
        """Step 4: Execute the tool with exception safety.

        Returns:
            ToolResult from tool, or ok=False ToolResult if an exception occurred.
        """
        try:
            ctx = (
                context
                if context is not None
                else {
                    "guard": self.guard,
                    "root": self.guard.root if self.guard else None,
                }
            )
            return tool.execute(args, context=ctx)
        except Exception as exc:
            return ToolResult(
                ok=False,
                output=f"Tool execution failed for '{tool.name}': {type(exc).__name__}: {exc}",
            )

    def cap_step(self, tool: Tool, result: ToolResult) -> ToolResult:
        """Step 5: Enforce hard output length caps with truncation notice.

        Returns:
            ToolResult with output capped to tool.max_output_chars and truncated_from set.
        """
        if len(result.output) > tool.max_output_chars:
            original_len = len(result.output)
            truncated_text = (
                result.output[: tool.max_output_chars]
                + f"\n... [Output truncated from {original_len} to {tool.max_output_chars} chars]"
            )
            result.output = truncated_text
            result.truncated_from = original_len
        return result

    def log_step(
        self,
        tool_name: str,
        args: dict[str, Any],
        decision: Decision | None,
        result: ToolResult,
        step: str,
    ) -> AuditEntry:
        """Step 6: Record call to the in-memory audit log and optional file logger."""
        audit_args = dict(args)
        audit_result = result
        if tool_name == "memory" and str(audit_args.get("operation", "")) in {
            "remember",
            "update",
            "forget",
        }:
            op = str(audit_args.get("operation", ""))
            raw_text = audit_args.pop("text", None)
            text_len = len(str(raw_text)) if raw_text is not None else None
            sanitized_args: dict[str, Any] = {"operation": op}
            if "id" in audit_args:
                sanitized_args["id"] = audit_args["id"]
            if text_len is not None:
                sanitized_args["length"] = text_len
            audit_args = sanitized_args
            id_part = f"id={sanitized_args.get('id')}" if "id" in sanitized_args else "id=?"
            len_part = f", length={text_len}" if text_len is not None else ""
            audit_result = ToolResult(
                ok=result.ok,
                output=f"memory.{op} ({id_part}{len_part})",
                truncated_from=result.truncated_from,
            )

        entry = AuditEntry(
            tool_name=tool_name,
            arguments=audit_args,
            decision=decision,
            result=audit_result,
            step=step,
            timestamp=time.time(),
        )
        self.audit_log.append(entry)
        if self.audit_logger is not None:
            self.audit_logger.log_tool_call(
                tool_name=tool_name,
                args=audit_args,
                decision=decision,
                result=audit_result,
                step=step,
            )
        return entry

    def run(self, call: ToolCall | str, args: dict[str, Any] | None = None) -> ToolResult:
        """Run a tool call through the complete six-step safety pipeline.

        Args:
            call: ToolCall instance or tool name string.
            args: Optional arguments dictionary (if call is a string).

        Returns:
            ToolResult representing the final outcome.
        """
        if isinstance(call, ToolCall):
            tool_name = call.name
            raw_arguments: Any = call.arguments
        else:
            tool_name = call
            raw_arguments = args if args is not None else {}

        # Step 0: Tool lookup
        tool = self.registry.get(tool_name)
        if tool is None:
            call_args = dict(raw_arguments) if isinstance(raw_arguments, dict) else {}
            result = ToolResult(
                ok=False,
                output=(
                    f"Unknown tool '{tool_name}'. "
                    f"Available tools: {self.registry.list_names()}"
                ),
            )
            result = inject_error_hint(result, tool_name=tool_name)
            self.log_step(
                tool_name=tool_name,
                args=call_args,
                decision=None,
                result=result,
                step="lookup_failed",
            )
            return result

        if getattr(tool, "is_mcp", False):
            policy_mode = getattr(self.policy, "mode", "ask")
            mode_str = policy_mode if isinstance(policy_mode, str) else "ask"
            active_names = {
                t.name for t in self.registry.for_model(mode=mode_str, offline=False)
            }
            if tool.name not in active_names:
                call_args = dict(raw_arguments) if isinstance(raw_arguments, dict) else {}
                inactive_res = ToolResult(
                    ok=False,
                    output=(
                        f"Tool '{tool.name}' is not available (excluded by MCP tool "
                        "selection or 16-tool budget). Use /tools select to enable it."
                    ),
                )
                self.log_step(
                    tool_name=tool.name,
                    args=call_args,
                    decision=None,
                    result=inactive_res,
                    step="inactive_mcp_tool",
                )
                return inactive_res

        # Step 1: REPAIR & VALIDATE
        repaired_args, _ = repair_tool_arguments(tool, raw_arguments)
        call_args = repaired_args
        try:
            self.validate_step(tool, call_args)
        except SchemaValidationError as exc:
            result = ToolResult(
                ok=False,
                output=f"Schema validation error for tool '{tool.name}': {exc.message}",
            )
            result = inject_error_hint(result, tool_name=tool.name)
            self.log_step(
                tool_name=tool.name,
                args=call_args,
                decision=None,
                result=result,
                step="validate_failed",
            )
            return result

        # Step 2: CONFINE
        try:
            self.confine_step(tool, call_args)
        except PathEscape as exc:
            result = ToolResult(
                ok=False,
                output=f"Path confinement escape blocked: {exc}",
            )
            result = inject_error_hint(result, tool_name=tool.name)
            self.log_step(
                tool_name=tool.name,
                args=call_args,
                decision=None,
                result=result,
                step="confine_failed",
            )
            return result

        # Step 3: PERMISSION
        decision = self.permission_step(tool, call_args)
        if not decision.allowed:
            result = ToolResult(
                ok=False,
                output=f"Permission denied for tool '{tool.name}': {decision.reason}",
            )
            result = inject_error_hint(result, tool_name=tool.name)
            self.log_step(
                tool_name=tool.name,
                args=call_args,
                decision=decision,
                result=result,
                step="permission_denied",
            )
            return result

        # Step 4: EXECUTE
        raw_result = self.execute_step(tool, call_args)

        # Step 5: CAP
        final_result = self.cap_step(tool, raw_result)

        # Step 5.25: UNTRUSTED WRAPPER (after the cap, so it cannot be truncated)
        if final_result.ok and (
            tool.untrusted
            or tool.name in {"fetch_url", "web_search"}
            or getattr(tool, "is_mcp", False)
        ):
            self.has_untrusted_content = True
        if final_result.ok and tool.untrusted:
            default_kind = "MCP tool output" if getattr(tool, "is_mcp", False) else "tool output"
            final_result = ToolResult(
                ok=True,
                output=wrap_untrusted(
                    final_result.output,
                    source=_untrusted_source(tool, call_args),
                    kind=UNTRUSTED_KINDS.get(tool.name, default_kind),
                ),
                truncated_from=final_result.truncated_from,
                changed_files=final_result.changed_files,
            )

        # Step 5.5: INJECT ERROR HINT IF FAILED
        if not final_result.ok:
            final_result = inject_error_hint(final_result, tool_name=tool.name)

        # Step 6: LOG
        self.log_step(
            tool_name=tool.name,
            args=call_args,
            decision=decision,
            result=final_result,
            step="executed",
        )

        return final_result
