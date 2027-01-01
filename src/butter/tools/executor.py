"""Tool execution pipeline enforcing safety, confinement, permissions, and auditing."""

from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from butter.core import Decision, ToolCall, ToolResult, wrap_untrusted
from butter.health.ladder import RepairLadder
from butter.health.ledger import FailureLedger
from butter.health.taxonomy import (
    DECISION_CLASSES,
    classify_tool_failure,
    event_for,
    path_from_args,
)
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
        ladder: RepairLadder | None = None,
        ledger: FailureLedger | None = None,
    ) -> None:
        self.registry = registry
        self.policy = policy
        self.guard = guard
        self.prompt_fn = prompt_fn
        self.audit_logger = audit_logger
        self.ladder = ladder
        self.ledger = ledger
        self.audit_log: list[AuditEntry] = []
        self.has_untrusted_content: bool = False
        self.max_output_chars_override: int | None = None
        self.failure_context: dict[str, Any] = {
            "session": "",
            "task_id": "",
            "turn": 0,
            "model": "",
            "provider": "",
        }
        self._attempts: dict[tuple[str, str, str], int] = {}
        self._pending_rows: dict[tuple[str, str], int] = {}
        if ladder is not None and getattr(ladder, "schema_for", None) is None:
            ladder.schema_for = self._schema_for

    def reset_task_state(self) -> None:
        """Reset per-task state (such as untrusted-read tracking)."""
        self.has_untrusted_content = False
        self._attempts.clear()
        self._pending_rows.clear()

    def set_failure_context(
        self,
        *,
        session: str | None = None,
        task_id: str | None = None,
        turn: int | None = None,
        model: str | None = None,
        provider: str | None = None,
    ) -> None:
        """Set the ledger context for the next tool calls in this task."""
        if session is not None:
            self.failure_context["session"] = session
        if task_id is not None:
            self.failure_context["task_id"] = task_id
        if turn is not None:
            self.failure_context["turn"] = turn
        if model is not None:
            self.failure_context["model"] = model
        if provider is not None:
            self.failure_context["provider"] = provider

    def _schema_for(self, tool_name: str) -> dict[str, Any] | None:
        """Return one tool's parameter schema for the ladder (no execution)."""
        tool = self.registry.get(tool_name)
        return tool.parameters if tool is not None else None

    def _fail(
        self,
        tool: Tool | str,
        args: dict[str, Any],
        decision: Decision | None,
        result: ToolResult,
        step: str,
        *,
        repaired: bool = False,
        exc: BaseException | None = None,
    ) -> ToolResult:
        """Classify one failure, apply the ladder, and record one ledger event."""
        tool_name = tool if isinstance(tool, str) else tool.name
        error_class = classify_tool_failure(
            tool_name, result.output, step=step, exc=exc, repaired=repaired
        )
        result.error_class = error_class
        path = path_from_args(args)
        attempt = 1
        is_decision = error_class in DECISION_CLASSES
        if step != "undo_unsupported" and not is_decision and self.ladder is not None:
            key = (tool_name, error_class, path)
            attempt = self._attempts.get(key, 0) + 1
            self._attempts[key] = attempt
            result = self.ladder.apply(
                error_class,
                result,
                tool_name=tool_name,
                args=args,
                attempt=attempt,
            )
        event = event_for(
            tool=tool_name,
            error_class=error_class,
            path=path,
            attempt=attempt,
            ladder_step=result.ladder_step or "",
            session=str(self.failure_context.get("session", "")),
            task_id=str(self.failure_context.get("task_id", "")),
            turn=int(self.failure_context.get("turn", 0) or 0),
            model=str(self.failure_context.get("model", "")),
            provider=str(self.failure_context.get("provider", "")),
        )
        if self.ledger is not None:
            row_id = self.ledger.record(event)
            if row_id and not is_decision:
                self._pending_rows[(tool_name, path)] = row_id
        if self.audit_logger is not None:
            self.audit_logger.log_failure(event.to_record())
        self.log_step(
            tool_name=tool_name,
            args=args,
            decision=decision,
            result=result,
            step=step,
        )
        return result

    def _mark_success(self, tool_name: str, args: dict[str, Any]) -> None:
        """Mark a previous failure recovered when the same call now succeeds."""
        path = path_from_args(args)
        row_id = self._pending_rows.pop((tool_name, path), None)
        if row_id is not None and self.ledger is not None:
            self.ledger.mark_recovered(row_id)
        for key in [key for key in self._attempts if key[0] == tool_name and key[2] == path]:
            self._attempts.pop(key, None)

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
        limit = (
            min(
                tool.max_output_chars,
                max(1500, self.max_output_chars_override)
                if tool.name in ("write_file", "edit_file")
                else self.max_output_chars_override,
            )
            if self.max_output_chars_override is not None
            else tool.max_output_chars
        )
        if len(result.output) > limit:
            original_len = len(result.output)
            if tool.name == "run_command":
                head_len = max(1, int(limit * 0.4))
                tail_len = max(1, limit - head_len)
                body = result.output[:head_len] + "\n...\n" + result.output[-tail_len:]
            else:
                body = result.output[:limit]
            hint = (
                " Use start_line/end_line on read_file to read a specific line range."
                if tool.name == "read_file"
                else ""
            )
            truncated_text = (
                body
                + f"\n... [Output truncated from {original_len} to {limit} chars]{hint}"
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
            if tool_name.strip().lower() in ("undo", "revert", "rollback"):
                result = ToolResult(
                    ok=False,
                    output=(
                        "There is no undo tool. Tell the user to use /undo (CLI) or "
                        "Reject in the review bar (VS Code). Do not edit files to imitate it."
                    ),
                )
                return self._fail(
                    tool_name, call_args, None, result, "undo_unsupported"
                )
            result = ToolResult(
                ok=False,
                output=(
                    f"Unknown tool '{tool_name}'. "
                    f"Available tools: {self.registry.list_names()}"
                ),
            )
            result = inject_error_hint(result, tool_name=tool_name)
            return self._fail(
                tool_name, call_args, None, result, "lookup_failed"
            )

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
                return self._fail(
                    tool, call_args, None, inactive_res, "inactive_mcp_tool"
                )

        # Step 1: REPAIR & VALIDATE
        repaired_args, repair_note = repair_tool_arguments(tool, raw_arguments)
        call_args = repaired_args
        repaired = bool(repair_note)
        try:
            self.validate_step(tool, call_args)
        except SchemaValidationError as exc:
            result = ToolResult(
                ok=False,
                output=f"Schema validation error for tool '{tool.name}': {exc.message}",
            )
            result = inject_error_hint(result, tool_name=tool.name)
            return self._fail(
                tool,
                call_args,
                None,
                result,
                "validate_failed",
                repaired=repaired,
            )

        # Step 2: CONFINE
        try:
            self.confine_step(tool, call_args)
        except PathEscape as exc:
            result = ToolResult(
                ok=False,
                output=f"Path confinement escape blocked: {exc}",
            )
            result = inject_error_hint(result, tool_name=tool.name)
            return self._fail(
                tool, call_args, None, result, "confine_failed"
            )

        # Step 3: PERMISSION
        decision = self.permission_step(tool, call_args)
        if not decision.allowed:
            result = ToolResult(
                ok=False,
                output=f"Permission denied for tool '{tool.name}': {decision.reason}",
            )
            result = inject_error_hint(result, tool_name=tool.name)
            return self._fail(
                tool, call_args, decision, result, "permission_denied"
            )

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

        # Step 5.5/6: LOG (once) and record failure context
        if final_result.ok:
            self.log_step(
                tool_name=tool.name,
                args=call_args,
                decision=decision,
                result=final_result,
                step="executed",
            )
            self._mark_success(tool.name, call_args)
        else:
            final_result = inject_error_hint(final_result, tool_name=tool.name)
            final_result = self._fail(
                tool, call_args, decision, final_result, "executed"
            )
            final_result = inject_error_hint(final_result, tool_name=tool.name)

        return final_result
