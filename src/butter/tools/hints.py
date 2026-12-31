"""Table-driven error hints for guiding small models during tool execution failures.

Per Part 3 Section 7.7: Small-model guardrail injections.
After tool errors, a short hint is appended to ToolResult.output to provide
immediate mechanical recovery guidance without requiring extra conversation turns.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from butter.core import ToolResult


@dataclass(frozen=True)
class ErrorHintRule:
    """Rule matching error text patterns to concise recovery hints."""

    pattern: str
    hint: str
    is_regex: bool = True


DEFAULT_ERROR_HINTS: tuple[ErrorHintRule, ...] = (
    # Confinement & traversal
    ErrorHintRule(
        pattern=(
            r"(?i)Path confinement escape blocked|Path traversal detected|"
            r"resolves outside workspace|escapes the workspace"
        ),
        hint=(
            "All paths must reside within the workspace root. "
            "Provide a relative path inside the workspace."
        ),
    ),
    # Tool lookup
    ErrorHintRule(
        pattern=r"Unknown tool '.*'",
        hint="Choose a valid tool name from the available tools list.",
    ),
    # File not found
    ErrorHintRule(
        pattern=r"File not found:",
        hint="Use 'list_files' to check directory contents or 'search_files' to locate the file.",
    ),
    # Directory not found
    ErrorHintRule(
        pattern=r"(Directory|Search path) not found:",
        hint="Use 'list_files' with path='.' to discover existing directories in the workspace.",
    ),
    # Type mismatch: dir vs file
    ErrorHintRule(
        pattern=r"Path is a directory, not a file",
        hint="Use 'list_files' to inspect directory contents instead of 'read_file'.",
    ),
    ErrorHintRule(
        pattern=r"Path is a file, not a directory",
        hint="Use 'read_file' to view file contents instead of 'list_files'.",
    ),
    # Binary file
    ErrorHintRule(
        pattern=r"Cannot read binary file",
        hint="Binary files cannot be read as text. Use 'search_files' or check the file extension.",
    ),
    # Search pattern issues
    ErrorHintRule(
        pattern=r"Missing required argument 'pattern'|pattern must be non-empty",
        hint="Provide a non-empty string pattern to search for in 'search_files'.",
    ),
    ErrorHintRule(
        pattern=r"Invalid regular expression",
        hint="Fix regular expression syntax, or set regex=false for a literal substring search.",
    ),
    # Schema validation errors
    ErrorHintRule(
        pattern=r"Missing required property:? '?([^'\n]+)'?",
        hint="Provide all required arguments declared in the tool schema.",
    ),
    ErrorHintRule(
        pattern=r"Schema validation error|Invalid type for",
        hint="Verify parameter names and types against the tool schema.",
    ),
    # Command denylist (must precede generic permission-denied hint)
    ErrorHintRule(
        pattern=r"Blocked by denylist",
        hint=(
            "This command matched a built-in safety denylist rule and cannot be executed. "
            "Use a safer, workspace-scoped alternative."
        ),
    ),
    # Permission denied
    ErrorHintRule(
        pattern=r"Permission denied for tool",
        hint="This operation was denied by policy. Request an alternative or ask the user.",
    ),
    # Content size cap
    ErrorHintRule(
        pattern=r"Content too large",
        hint="Reduce content size under 200 KB or split the output into smaller files.",
    ),
    # Post-edit syntax check (Session 7.8)
    ErrorHintRule(
        pattern=r"(?i)syntax error in '",
        hint=(
            "Fix the syntax error at the reported line, then re-apply the edit. "
            "The write was rolled back, so the file is unchanged."
        ),
    ),
    # Mandatory stale-file guard (Session 7.9)
    ErrorHintRule(
        pattern=r"file changed on disk since last read",
        hint="Call read_file on this file, then re-apply the edit with the current text.",
    ),
    ErrorHintRule(
        pattern=r"would clobber",
        hint="The file appeared on disk; call read_file to inspect it before writing.",
    ),
    # Edit exact-match errors
    ErrorHintRule(
        pattern=r"old_text not found",
        hint="Re-read the file with 'read_file' and copy the exact text including indentation.",
    ),
    ErrorHintRule(
        pattern=r"old_text matches \d+ places",
        hint="Include more surrounding lines in 'old_text' so it matches only once.",
    ),
    ErrorHintRule(
        pattern=r"old_text must be non-empty",
        hint="Provide the exact non-empty text snippet to replace in 'old_text'.",
    ),
    # Shell execution errors
    ErrorHintRule(
        pattern=r"Command timed out after",
        hint=(
            "Command exceeded timeout and was killed. "
            "Pass a higher 'timeout_seconds' (up to 300) or run a shorter command."
        ),
    ),
    ErrorHintRule(
        pattern=r"Command must be non-empty",
        hint="Provide a non-empty shell command in 'command'.",
    ),
    # Execution crash
    ErrorHintRule(
        pattern=r"Tool execution failed for",
        hint=(
            "The tool encountered an unexpected error. "
            "Verify arguments and try a different approach."
        ),
    ),
)


def find_error_hint(
    output: str,
    rules: tuple[ErrorHintRule, ...] = DEFAULT_ERROR_HINTS,
) -> str | None:
    """Find the first matching hint for a given tool error output.

    Args:
        output: Error output text from a failed tool execution.
        rules: Tuple of ErrorHintRules to check against.

    Returns:
        Hint string if matched, otherwise None.
    """
    for rule in rules:
        if rule.is_regex:
            if re.search(rule.pattern, output):
                return rule.hint
        elif rule.pattern in output:
            return rule.hint
    return None


_WEB_BACKEND_FAILURE_RE = re.compile(
    r"(?i)(?:"
    r"web_search failed:"
    r"|server returned an error \(HTTP \d{3}\)"
    r"|request was refused or the page was not found \(HTTP \d{3}\)"
    r"|request timed out after "
    r"|request failed \([A-Za-z]+\)"
    r"|unexpected HTTP status \d{3}"
    r"|connection refused by host"
    r"|DNS failure:"
    r"|could not connect to host"
    r")"
)


def _is_web_backend_failure(output: str) -> bool:
    """Return True for web_search/fetch_url backend failures, not refusals."""
    return _WEB_BACKEND_FAILURE_RE.search(output) is not None


def inject_error_hint(
    result: ToolResult,
    tool_name: str | None = None,
    rules: tuple[ErrorHintRule, ...] = DEFAULT_ERROR_HINTS,
) -> ToolResult:
    """Append a concise recovery hint to ToolResult.output if the result failed.

    If result.ok is True or if the output already contains 'Hint:', the result
    is left untouched.

    Args:
        result: The ToolResult to inspect and enhance.
        tool_name: Optional tool name for context.
        rules: Rules tuple to match against.

    Returns:
        ToolResult with recovery hint appended when applicable.
    """
    if result.ok:
        return result

    if "Hint:" in result.output:
        return result

    hint = find_error_hint(result.output, rules=rules)
    if not hint:
        is_web_failure = _is_web_backend_failure(result.output) and (
            tool_name in ("web_search", "fetch_url") or "web_search failed:" in result.output
        )
        if is_web_failure:
            hint = "Check the query or URL and try again."
        elif any(
            kw in result.output.lower()
            for kw in (
                "syntax error",
                "exit code:",
                "traceback",
                "nameerror",
                "importerror",
                "modulenotfounderror",
                "attributeerror",
                "indentationerror",
            )
        ):
            return result
        else:
            hint = (
                "Verify tool arguments against schema and check workspace files before retrying."
            )

    result.output = f"{result.output}\nHint: {hint}"
    return result
