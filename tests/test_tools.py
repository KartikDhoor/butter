"""Unit tests for tool base class, registry, and schema validator."""

from __future__ import annotations

from typing import Any

import pytest

from butter.core import Risk, ToolResult
from butter.tools import (
    DuplicateToolError,
    SchemaValidationError,
    Tool,
    ToolNotFoundError,
    ToolRegistry,
    validate_arguments,
    validate_schema,
)


class DummyTool(Tool):
    """A concrete dummy tool implementation for testing."""

    name = "dummy_tool"
    description = "A dummy tool for unit testing purposes with full explanation."
    description_short = "Short dummy tool description for small-model honesty."
    risk = Risk.READ
    parameters = {
        "type": "object",
        "properties": {
            "query": {"type": "string"},
            "count": {"type": "integer", "minimum": 1, "maximum": 50},
            "verbose": {"type": "boolean"},
            "format": {"type": "string", "enum": ["json", "text", "csv"]},
            "tags": {"type": "array", "items": {"type": "string"}},
            "config": {
                "type": "object",
                "properties": {
                    "timeout": {"type": "number"},
                },
                "required": ["timeout"],
            },
        },
        "required": ["query"],
    }
    max_output_chars = 3000

    def execute(self, args: dict[str, Any], context: Any = None) -> ToolResult:
        query = args["query"]
        return ToolResult(ok=True, output=f"Executed query: {query}")


class TestToolBaseClass:
    """Tests for Tool base class metadata and validation."""

    def test_tool_definition_and_execution(self) -> None:
        tool = DummyTool()
        assert tool.name == "dummy_tool"
        assert "full explanation" in tool.description
        assert "small-model honesty" in tool.description_short
        assert tool.risk == Risk.READ
        assert tool.max_output_chars == 3000
        assert tool.hard_output_cap == 3000
        assert tool.schema == DummyTool.parameters
        assert "dummy_tool" in repr(tool)

        # Execution
        result = tool.execute({"query": "hello"})
        assert result.ok is True
        assert result.output == "Executed query: hello"

    def test_tool_instantiation_with_constructor_args(self) -> None:
        class DynamicTool(Tool):
            def execute(self, args: dict[str, Any], context: Any = None) -> ToolResult:
                return ToolResult(ok=True, output="done")

        tool = DynamicTool(
            name="custom_tool",
            description="Full description for custom tool.",
            description_short="Short desc.",
            risk=Risk.WRITE,
            parameters={"type": "object", "properties": {"target": {"type": "string"}}},
            max_output_chars=4500,
        )
        assert tool.name == "custom_tool"
        assert tool.risk == Risk.WRITE
        assert tool.hard_output_cap == 4500
        assert tool.description_short == "Short desc."

    def test_missing_or_empty_name_raises(self) -> None:
        class NoNameTool(Tool):
            description = "Desc"
            description_short = "Short"
            risk = Risk.READ

            def execute(self, args: dict[str, Any], context: Any = None) -> ToolResult:
                return ToolResult(ok=True, output="")

        with pytest.raises(ValueError, match="non-empty string 'name'"):
            NoNameTool(name="")

    def test_missing_full_description_raises(self) -> None:
        class NoDescTool(Tool):
            name = "valid_name"
            description_short = "Short"
            risk = Risk.READ

            def execute(self, args: dict[str, Any], context: Any = None) -> ToolResult:
                return ToolResult(ok=True, output="")

        with pytest.raises(ValueError, match="non-empty full 'description'"):
            NoDescTool(description="")

    def test_missing_short_description_raises(self) -> None:
        class NoShortDescTool(Tool):
            name = "valid_name"
            description = "Full description"
            risk = Risk.READ

            def execute(self, args: dict[str, Any], context: Any = None) -> ToolResult:
                return ToolResult(ok=True, output="")

        with pytest.raises(ValueError, match="non-empty 'description_short'"):
            NoShortDescTool(description_short="   ")

    def test_invalid_risk_type_raises(self) -> None:
        class BadRiskTool(Tool):
            name = "valid_name"
            description = "Full description"
            description_short = "Short"

            def execute(self, args: dict[str, Any], context: Any = None) -> ToolResult:
                return ToolResult(ok=True, output="")

        with pytest.raises(TypeError, match="instance of core.Risk"):
            BadRiskTool(risk="READ")  # type: ignore[arg-type]

    def test_invalid_parameters_type_raises(self) -> None:
        class BadParamsTool(Tool):
            name = "valid_name"
            description = "Full description"
            description_short = "Short"
            risk = Risk.READ

            def execute(self, args: dict[str, Any], context: Any = None) -> ToolResult:
                return ToolResult(ok=True, output="")

        with pytest.raises(TypeError, match="JSON schema dict"):
            BadParamsTool(parameters="not a dict")  # type: ignore[arg-type]

    def test_non_positive_hard_output_cap_raises(self) -> None:
        class BadCapTool(Tool):
            name = "valid_name"
            description = "Full description"
            description_short = "Short"
            risk = Risk.READ

            def execute(self, args: dict[str, Any], context: Any = None) -> ToolResult:
                return ToolResult(ok=True, output="")

        with pytest.raises(ValueError, match="positive integer 'max_output_chars'"):
            BadCapTool(max_output_chars=0)

        with pytest.raises(ValueError, match="positive integer 'max_output_chars'"):
            BadCapTool(max_output_chars=-100)

    def test_to_ollama_tool_formats(self) -> None:
        tool = DummyTool()
        full_spec = tool.to_ollama_tool(compact=False)
        assert full_spec["type"] == "function"
        assert full_spec["function"]["name"] == "dummy_tool"
        assert full_spec["function"]["description"] == tool.description
        assert full_spec["function"]["parameters"] == DummyTool.parameters

        compact_spec = tool.to_ollama_tool(compact=True)
        assert compact_spec["function"]["description"] == tool.description_short

    def test_validate_args_helper_on_tool(self) -> None:
        tool = DummyTool()
        tool.validate_args({"query": "valid search"})
        with pytest.raises(SchemaValidationError):
            tool.validate_args({"query": 123})


class TestToolRegistry:
    """Tests for ToolRegistry registration, lookup, duplicate checks, and filtering."""

    def test_registration_and_lookup(self) -> None:
        registry = ToolRegistry()
        tool = DummyTool()
        registry.register(tool)

        assert len(registry) == 1
        assert "dummy_tool" in registry
        assert registry.get("dummy_tool") is tool
        assert registry.get_tool("dummy_tool") is tool
        assert registry["dummy_tool"] is tool
        assert registry.list_names() == ["dummy_tool"]
        assert registry.list_tools() == [tool]
        assert list(registry) == [tool]

    def test_duplicate_registration_rejected(self) -> None:
        registry = ToolRegistry()
        tool1 = DummyTool()
        registry.register(tool1)

        tool2 = DummyTool()
        with pytest.raises(DuplicateToolError, match="Cannot register duplicate tool 'dummy_tool'"):
            registry.register(tool2)

    def test_register_non_tool_raises_type_error(self) -> None:
        registry = ToolRegistry()
        with pytest.raises(TypeError, match="Expected Tool instance"):
            registry.register("not a tool")  # type: ignore[arg-type]

    def test_lookup_unregistered_tool(self) -> None:
        registry = ToolRegistry()
        assert registry.get("non_existent") is None

        with pytest.raises(ToolNotFoundError, match="Tool 'non_existent' is not registered"):
            registry.get_tool("non_existent")

    def test_unregister_tool(self) -> None:
        registry = ToolRegistry()
        tool = DummyTool()
        registry.register(tool)
        assert len(registry) == 1

        unregistered = registry.unregister("dummy_tool")
        assert unregistered is tool
        assert len(registry) == 0
        assert registry.unregister("dummy_tool") is None

    def test_for_model_filtering_modes(self) -> None:
        registry = ToolRegistry()

        class ReadTool(Tool):
            name = "read_t"
            description = "Read full"
            description_short = "Read short"
            risk = Risk.READ

            def execute(self, args: dict[str, Any], context: Any = None) -> ToolResult:
                return ToolResult(ok=True, output="")

        class WriteTool(Tool):
            name = "write_t"
            description = "Write full"
            description_short = "Write short"
            risk = Risk.WRITE

            def execute(self, args: dict[str, Any], context: Any = None) -> ToolResult:
                return ToolResult(ok=True, output="")

        class NetTool(Tool):
            name = "net_t"
            description = "Net full"
            description_short = "Net short"
            risk = Risk.NETWORK

            def execute(self, args: dict[str, Any], context: Any = None) -> ToolResult:
                return ToolResult(ok=True, output="")

        read_t = ReadTool()
        write_t = WriteTool()
        net_t = NetTool()

        registry.register(read_t)
        registry.register(write_t)
        registry.register(net_t)

        # Plan mode: only READ tools exposed
        plan_tools = registry.for_model(mode="plan", offline=False)
        assert plan_tools == [read_t]

        # Offline mode: NETWORK tools excluded
        offline_tools = registry.for_model(mode="ask", offline=True)
        assert read_t in offline_tools
        assert write_t in offline_tools
        assert net_t not in offline_tools

        # Online normal mode: all exposed
        online_tools = registry.for_model(mode="ask", offline=False)
        assert len(online_tools) == 3


class TestSchemaValidator:
    """Tests for JSON-schema-subset validator."""

    def test_valid_arguments_pass(self) -> None:
        schema = {
            "type": "object",
            "properties": {
                "name": {"type": "string"},
                "age": {"type": "integer"},
                "score": {"type": "number"},
                "active": {"type": "boolean"},
                "items": {"type": "array", "items": {"type": "string"}},
                "role": {"type": "string", "enum": ["admin", "user"]},
            },
            "required": ["name", "age"],
        }
        valid_args = {
            "name": "Alice",
            "age": 30,
            "score": 98.5,
            "active": True,
            "items": ["apple", "banana"],
            "role": "admin",
        }
        validate_arguments(schema, valid_args)

    def test_arguments_must_be_dict(self) -> None:
        schema = {"type": "object"}
        with pytest.raises(SchemaValidationError, match="Arguments must be an object/dict"):
            validate_arguments(schema, ["not", "a", "dict"])  # type: ignore[arg-type]

    def test_missing_required_fields_fails(self) -> None:
        schema = {
            "type": "object",
            "properties": {"path": {"type": "string"}},
            "required": ["path"],
        }
        with pytest.raises(SchemaValidationError, match="Missing required field 'path'"):
            validate_arguments(schema, {})

    def test_wrong_type_string_fails(self) -> None:
        schema = {
            "type": "object",
            "properties": {"path": {"type": "string"}},
        }
        with pytest.raises(SchemaValidationError, match="Expected type 'string', but got 'int'"):
            validate_arguments(schema, {"path": 1234})

    def test_wrong_type_number_fails(self) -> None:
        schema = {
            "type": "object",
            "properties": {"count": {"type": "number"}},
        }
        with pytest.raises(SchemaValidationError, match="Expected type 'number', but got 'str'"):
            validate_arguments(schema, {"count": "5"})

    def test_boolean_is_not_treated_as_number_or_integer(self) -> None:
        schema = {
            "type": "object",
            "properties": {
                "count": {"type": "integer"},
                "ratio": {"type": "number"},
            },
        }
        # In Python, isinstance(True, int) is True; our validator must strictly reject bool
        with pytest.raises(
            SchemaValidationError, match="Expected type 'integer', but got 'boolean'"
        ):
            validate_arguments(schema, {"count": True})

        with pytest.raises(
            SchemaValidationError, match="Expected type 'number', but got 'boolean'"
        ):
            validate_arguments(schema, {"ratio": False})

    def test_wrong_type_boolean_fails(self) -> None:
        schema = {
            "type": "object",
            "properties": {"verbose": {"type": "boolean"}},
        }
        with pytest.raises(SchemaValidationError, match="Expected type 'boolean', but got 'int'"):
            validate_arguments(schema, {"verbose": 1})

    def test_wrong_type_array_fails(self) -> None:
        schema = {
            "type": "object",
            "properties": {"tags": {"type": "array"}},
        }
        with pytest.raises(SchemaValidationError, match="Expected type 'array', but got 'dict'"):
            validate_arguments(schema, {"tags": {"not": "array"}})

    def test_array_items_validation_fails(self) -> None:
        schema = {
            "type": "object",
            "properties": {"tags": {"type": "array", "items": {"type": "string"}}},
        }
        with pytest.raises(SchemaValidationError, match="Expected type 'string', but got 'int'"):
            validate_arguments(schema, {"tags": ["good", 999]})

    def test_enum_violation_fails(self) -> None:
        schema = {
            "type": "object",
            "properties": {"mode": {"type": "string", "enum": ["fast", "safe"]}},
        }
        with pytest.raises(SchemaValidationError, match="is not one of allowed enum values"):
            validate_arguments(schema, {"mode": "wild"})

    def test_minimum_and_maximum_bounds(self) -> None:
        schema = {
            "type": "object",
            "properties": {"port": {"type": "integer", "minimum": 1, "maximum": 65535}},
        }
        validate_arguments(schema, {"port": 8080})

        with pytest.raises(SchemaValidationError, match="is less than minimum 1"):
            validate_arguments(schema, {"port": 0})

        with pytest.raises(SchemaValidationError, match="is greater than maximum 65535"):
            validate_arguments(schema, {"port": 70000})

    def test_nested_object_validation(self) -> None:
        schema = {
            "type": "object",
            "properties": {
                "server": {
                    "type": "object",
                    "properties": {
                        "host": {"type": "string"},
                        "port": {"type": "integer"},
                    },
                    "required": ["host"],
                }
            },
        }
        validate_arguments(schema, {"server": {"host": "localhost", "port": 80}})

        with pytest.raises(SchemaValidationError, match="Missing required field 'host'"):
            validate_arguments(schema, {"server": {"port": 80}})

    def test_null_type_and_empty_schema(self) -> None:
        validate_schema({}, {"anything": 123})
        schema_null = {"type": "null"}
        validate_schema(schema_null, None)
        with pytest.raises(SchemaValidationError, match="Expected type 'null'"):
            validate_schema(schema_null, "not null")

    def test_union_types_and_untyped_enum(self) -> None:
        schema_union = {"type": ["string", "null"]}
        validate_schema(schema_union, "valid")
        validate_schema(schema_union, None)
        with pytest.raises(SchemaValidationError, match="Expected type 'string, null'"):
            validate_schema(schema_union, 123)

        schema_enum_only = {"enum": ["a", "b"]}
        validate_schema(schema_enum_only, "a")
        with pytest.raises(SchemaValidationError, match="is not one of allowed enum"):
            validate_schema(schema_enum_only, "c")

    def test_array_without_items_and_extra_properties(self) -> None:
        schema_array = {"type": "array"}
        validate_schema(schema_array, [1, "two", False])

        schema_extra = {
            "type": "object",
            "properties": {"known": {"type": "string"}},
        }
        # Unknown extra properties pass through smoothly
        validate_arguments(schema_extra, {"known": "ok", "extra": 999})
