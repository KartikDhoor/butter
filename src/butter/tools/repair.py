"""Automatic mechanical repair for tool call arguments.

Implements Part 3 Section 9.2 of the technical specification:
- Parse JSON string arguments
- Unwrap stray envelope dictionaries (e.g. {"parameters": {...}})
- Map known parameter key aliases to declared schema properties
- Coerce stringified numbers, booleans, and arrays into schema-matching types
- Strip trailing spaces and quotation wrappers from file paths
- Inject declared schema defaults for missing optional arguments
- Filter out unneeded extra arguments
"""

from __future__ import annotations

import copy
import json
import re
from typing import Any

from butter.tools.base import Tool

# Common small-model aliases mapped to canonical property names
DEFAULT_ALIAS_MAP: dict[str, list[str]] = {
    "path": [
        "file",
        "filepath",
        "file_path",
        "filename",
        "file_name",
        "dir",
        "directory",
        "dir_path",
        "folder",
        "target",
        "path_name",
    ],
    "pattern": [
        "query",
        "regex",
        "search",
        "text",
        "search_term",
        "keyword",
        "term",
    ],
    "content": [
        "text",
        "data",
        "body",
        "code",
        "contents",
        "value",
        "new_content",
    ],
    "old_text": [
        "old",
        "target_text",
        "search",
        "find",
        "before",
        "original",
    ],
    "new_text": [
        "new",
        "replacement",
        "replace",
        "after",
        "updated",
    ],
    "command": [
        "cmd",
        "shell_command",
        "script",
        "bash",
        "powershell",
    ],
    "timeout_seconds": [
        "timeout",
        "timeout_sec",
        "max_seconds",
    ],
    "max_results": [
        "limit",
        "max_matches",
        "count",
        "max",
    ],
    "max_lines": [
        "lines",
        "limit",
        "max",
    ],
    "offset": [
        "start",
        "start_line",
        "line_offset",
    ],
    "start_line": [
        "start",
        "offset",
        "from_line",
        "line_start",
        "start_offset",
    ],
    "end_line": [
        "end",
        "to_line",
        "line_end",
        "end_offset",
    ],
    "glob": [
        "filter",
        "file_pattern",
        "extension",
        "include",
    ],
    "regex": [
        "is_regex",
        "use_regex",
        "regular_expression",
    ],
}

ENVELOPE_KEYS = ("parameters", "arguments", "args", "input", "params", "tool_input")


def _try_parse_json_string(text: str) -> tuple[Any, bool]:
    """Attempt to parse a string as JSON, stripping code fences if present."""
    cleaned = text.strip()
    if cleaned.startswith("```"):
        cleaned = re.sub(r"^```(?:json)?\s*", "", cleaned, flags=re.IGNORECASE)
        cleaned = re.sub(r"\s*```$", "", cleaned)
        cleaned = cleaned.strip()

    try:
        return json.loads(cleaned), True
    except (json.JSONDecodeError, ValueError):
        # Fallback: attempt regex fix for unquoted identifiers
        try:
            fixed = re.sub(r'([{\s,])([a-zA-Z_][a-zA-Z0-9_]*)\s*:', r'\1"\2":', cleaned)
            return json.loads(fixed), True
        except (json.JSONDecodeError, ValueError):
            return text, False


def _unwrap_envelope(args: dict[str, Any], repairs: list[str]) -> dict[str, Any]:
    """Unwrap stray container objects such as {"parameters": {...}}."""
    if len(args) == 1:
        key = next(iter(args.keys()))
        if key.lower() in ENVELOPE_KEYS:
            inner = args[key]
            if isinstance(inner, dict):
                repairs.append(f"Unwrapped '{key}' envelope")
                return inner
            elif isinstance(inner, str):
                parsed, ok = _try_parse_json_string(inner)
                if ok and isinstance(parsed, dict):
                    repairs.append(f"Parsed and unwrapped '{key}' envelope")
                    return parsed
    return args


def _map_aliases(
    args: dict[str, Any], schema_properties: dict[str, Any], tool: Tool, repairs: list[str]
) -> dict[str, Any]:
    """Map known parameter aliases to expected schema property names."""
    repaired = dict(args)

    # Tool-specific alias overrides
    tool_aliases: dict[str, str] = getattr(tool, "aliases", {})
    for alias_key, target_prop in tool_aliases.items():
        if alias_key in repaired and target_prop not in repaired:
            repaired[target_prop] = repaired.pop(alias_key)
            repairs.append(f"Mapped alias '{alias_key}' -> '{target_prop}'")

    # Global common aliases
    for canonical_prop in schema_properties:
        if canonical_prop not in repaired:
            candidate_aliases = DEFAULT_ALIAS_MAP.get(canonical_prop, [])
            for alias in candidate_aliases:
                if alias in repaired:
                    repaired[canonical_prop] = repaired.pop(alias)
                    repairs.append(f"Mapped alias '{alias}' -> '{canonical_prop}'")
                    break

    return repaired


def _clean_path_strings(
    args: dict[str, Any], schema_properties: dict[str, Any], tool: Tool, repairs: list[str]
) -> dict[str, Any]:
    """Strip whitespace and surrounding quotes from path and string parameters."""
    repaired = dict(args)
    path_keys = set(getattr(tool, "path_parameters", ())) | {"path"}

    for key, val in list(repaired.items()):
        if isinstance(val, str) and key in path_keys:
            cleaned = val.strip()
            # Strip outer matching quotation marks if present
            if (cleaned.startswith('"') and cleaned.endswith('"')) or (
                cleaned.startswith("'") and cleaned.endswith("'")
            ):
                cleaned = cleaned[1:-1].strip()
                repairs.append(f"Stripped quotes from '{key}'")

            if cleaned != val:
                repaired[key] = cleaned
                repairs.append(f"Normalized string/path '{key}'")
    return repaired


def _coerce_types(
    args: dict[str, Any], schema_properties: dict[str, Any], repairs: list[str]
) -> dict[str, Any]:
    """Coerce stringified values to declared schema types."""
    repaired = dict(args)

    for prop_name, prop_schema in schema_properties.items():
        if prop_name not in repaired:
            continue

        val = repaired[prop_name]
        expected_type = prop_schema.get("type")

        # Integer coercion
        if expected_type == "integer":
            if isinstance(val, str):
                try:
                    repaired[prop_name] = int(val.strip())
                    repairs.append(f"Coerced '{prop_name}' string '{val}' -> int")
                except ValueError:
                    pass
            elif isinstance(val, float) and val.is_integer():
                repaired[prop_name] = int(val)
                repairs.append(f"Coerced '{prop_name}' float -> int")

        # Number / float coercion
        elif expected_type == "number":
            if isinstance(val, str):
                try:
                    repaired[prop_name] = float(val.strip())
                    repairs.append(f"Coerced '{prop_name}' string '{val}' -> float")
                except ValueError:
                    pass

        # Boolean coercion
        elif expected_type == "boolean":
            if isinstance(val, str):
                lowered = val.strip().lower()
                if lowered in ("true", "1", "yes", "t"):
                    repaired[prop_name] = True
                    repairs.append(f"Coerced '{prop_name}' string '{val}' -> True")
                elif lowered in ("false", "0", "no", "f"):
                    repaired[prop_name] = False
                    repairs.append(f"Coerced '{prop_name}' string '{val}' -> False")
            elif isinstance(val, (int, float)):
                repaired[prop_name] = bool(val)
                repairs.append(f"Coerced '{prop_name}' number -> bool")

        # String coercion
        elif expected_type == "string":
            if isinstance(val, (int, float, bool)) and not isinstance(val, str):
                repaired[prop_name] = str(val)
                repairs.append(f"Coerced '{prop_name}' to string")

        # Array coercion
        elif expected_type == "array":
            if isinstance(val, str):
                parsed, ok = _try_parse_json_string(val)
                if ok and isinstance(parsed, list):
                    repaired[prop_name] = parsed
                    repairs.append(f"Parsed '{prop_name}' JSON array string")
                else:
                    repaired[prop_name] = [val]
                    repairs.append(f"Wrapped '{prop_name}' string into single-item array")

    return repaired


def _apply_defaults(
    args: dict[str, Any], schema_properties: dict[str, Any], repairs: list[str]
) -> dict[str, Any]:
    """Inject declared schema defaults for missing optional arguments."""
    repaired = dict(args)
    for prop_name, prop_schema in schema_properties.items():
        if prop_name not in repaired and "default" in prop_schema:
            repaired[prop_name] = copy.deepcopy(prop_schema["default"])
            repairs.append(f"Applied default for '{prop_name}'")
    return repaired


def _filter_extra_arguments(
    args: dict[str, Any], schema_properties: dict[str, Any], repairs: list[str]
) -> dict[str, Any]:
    """Drop unrecognized arguments not present in tool schema."""
    if not schema_properties:
        return args

    repaired: dict[str, Any] = {}
    for key, val in args.items():
        if key in schema_properties:
            repaired[key] = val
        else:
            repairs.append(f"Dropped unknown argument '{key}'")
    return repaired


def repair_tool_arguments(tool: Tool, raw_args: Any) -> tuple[dict[str, Any], list[str]]:
    """Mechanically repair tool call arguments per Part 3 Section 9.2.

    Args:
        tool: The target Tool instance providing schema parameters.
        raw_args: The arguments received from model (dict, JSON string, or envelope).

    Returns:
        Tuple of (repaired_args_dict, list_of_repairs_applied).
    """
    repairs: list[str] = []

    # 1. Unpack string arguments
    args: Any = raw_args
    if isinstance(args, str):
        parsed, ok = _try_parse_json_string(args)
        if ok and isinstance(parsed, dict):
            args = parsed
            repairs.append("Parsed JSON string arguments")
        else:
            # If string couldn't be parsed as a dict, return as is for schema error
            return {}, ["Failed to parse string arguments as JSON object"]

    if not isinstance(args, dict):
        return {}, [f"Arguments are of type {type(args).__name__}, expected object"]

    schema_properties: dict[str, Any] = tool.parameters.get("properties", {})

    # 2. Unwrap envelopes (e.g. {"parameters": {...}})
    args = _unwrap_envelope(args, repairs)

    # 3. Map parameter aliases
    args = _map_aliases(args, schema_properties, tool, repairs)

    # 4. Clean path strings and quotes
    args = _clean_path_strings(args, schema_properties, tool, repairs)

    # 5. Coerce types (string -> int/float/bool/array)
    args = _coerce_types(args, schema_properties, repairs)

    # 6. Apply schema defaults
    args = _apply_defaults(args, schema_properties, repairs)

    # 7. Drop extra unrecognized arguments
    args = _filter_extra_arguments(args, schema_properties, repairs)

    return args, repairs
