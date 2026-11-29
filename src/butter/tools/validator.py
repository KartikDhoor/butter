"""JSON Schema subset validator for tool arguments.

Supports:
- type: object, string, number, integer, boolean, array
- required fields for objects
- enum constraints
- array item validation
- minimum / maximum numerical bounds
- clear, descriptive error messages for LLM feedback loops
"""

from __future__ import annotations

from typing import Any


class SchemaValidationError(ValueError):
    """Raised when tool arguments fail to satisfy the declared JSON schema."""

    def __init__(self, message: str, path: str = "$") -> None:
        self.message = message
        self.path = path
        super().__init__(f"Validation error at '{path}': {message}")


def validate_schema(schema: dict[str, Any], value: Any, path: str = "$") -> None:
    """Validate a value against a JSON Schema subset definition.

    Args:
        schema: The JSON schema subset definition dict.
        value: The value to validate.
        path: Path descriptor for error tracing (e.g. '$.parameters.path').

    Raises:
        SchemaValidationError: If value violates type, required, enum, or bounds.
    """
    if not schema:
        return

    # Check enum constraint first (applies regardless of type)
    if "enum" in schema:
        allowed = schema["enum"]
        if value not in allowed:
            raise SchemaValidationError(
                f"Value {value!r} is not one of allowed enum values: {allowed!r}",
                path=path,
            )

    # Check type constraint
    expected_type = schema.get("type")
    if expected_type:
        _check_type(expected_type, value, path)

    # Type-specific validations
    if expected_type == "object" or (expected_type is None and isinstance(value, dict)):
        _validate_object(schema, value, path)
    elif expected_type == "array" or (expected_type is None and isinstance(value, list)):
        _validate_array(schema, value, path)
    elif expected_type in ("number", "integer"):
        _validate_bounds(schema, value, path)


def _check_type(expected_type: str | list[str], value: Any, path: str) -> None:
    """Verify that value matches expected schema type."""
    types = [expected_type] if isinstance(expected_type, str) else expected_type

    matched = False
    for t in types:
        if t == "object" and isinstance(value, dict):
            matched = True
            break
        elif t == "string" and isinstance(value, str):
            matched = True
            break
        elif t == "boolean" and isinstance(value, bool):
            matched = True
            break
        elif t == "integer" and isinstance(value, int) and not isinstance(value, bool):
            matched = True
            break
        elif (
            t == "number"
            and isinstance(value, (int, float))
            and not isinstance(value, bool)
        ):
            matched = True
            break
        elif t == "array" and isinstance(value, list):
            matched = True
            break
        elif t in ("null", "None") and value is None:
            matched = True
            break

    if not matched:
        type_desc = ", ".join(types)
        actual_desc = "boolean" if isinstance(value, bool) else type(value).__name__
        raise SchemaValidationError(
            f"Expected type '{type_desc}', but got '{actual_desc}' ({value!r})",
            path=path,
        )


def _validate_object(schema: dict[str, Any], value: Any, path: str) -> None:
    """Validate object properties and required fields."""
    if not isinstance(value, dict):
        return

    # Check required fields
    required = schema.get("required", [])
    for field in required:
        if field not in value:
            field_path = f"{path}.{field}" if path != "$" else field
            raise SchemaValidationError(
                f"Missing required field '{field}'", path=field_path
            )

    # Check property schemas
    properties = schema.get("properties", {})
    for prop_name, prop_val in value.items():
        if prop_name in properties:
            prop_schema = properties[prop_name]
            prop_path = f"{path}.{prop_name}" if path != "$" else prop_name
            validate_schema(prop_schema, prop_val, path=prop_path)


def _validate_array(schema: dict[str, Any], value: Any, path: str) -> None:
    """Validate array items against item schema."""
    if not isinstance(value, list):
        return

    items_schema = schema.get("items")
    if items_schema and isinstance(items_schema, dict):
        for index, item in enumerate(value):
            item_path = f"{path}[{index}]"
            validate_schema(items_schema, item, path=item_path)


def _validate_bounds(schema: dict[str, Any], value: Any, path: str) -> None:
    """Validate minimum and maximum bounds for numeric values."""
    if "minimum" in schema and value < schema["minimum"]:
        raise SchemaValidationError(
            f"Value {value} is less than minimum {schema['minimum']}", path=path
        )

    if "maximum" in schema and value > schema["maximum"]:
        raise SchemaValidationError(
            f"Value {value} is greater than maximum {schema['maximum']}", path=path
        )


def validate_arguments(schema: dict[str, Any], args: dict[str, Any]) -> None:
    """Top-level helper to validate a dictionary of tool arguments against schema.

    Args:
        schema: The tool's parameters schema (typically type: object).
        args: The arguments passed to the tool.

    Raises:
        SchemaValidationError: If args is not a dict or violates the schema.
    """
    if not isinstance(args, dict):
        actual_desc = "boolean" if isinstance(args, bool) else type(args).__name__
        raise SchemaValidationError(
            f"Arguments must be an object/dict, but got '{actual_desc}'", path="$"
        )

    validate_schema(schema, args, path="$")
