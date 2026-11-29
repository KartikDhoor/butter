"""Butter tool framework, registry, schema validation, and execution pipeline."""

from butter.tools.base import Tool
from butter.tools.executor import AuditEntry, ToolExecutor
from butter.tools.read_tools import (
    ListFilesTool,
    ReadFileTool,
    SearchFilesTool,
    create_default_registry,
)
from butter.tools.registry import DuplicateToolError, ToolNotFoundError, ToolRegistry
from butter.tools.validator import (
    SchemaValidationError,
    validate_arguments,
    validate_schema,
)

__all__ = [
    "AuditEntry",
    "DuplicateToolError",
    "ListFilesTool",
    "ReadFileTool",
    "SchemaValidationError",
    "SearchFilesTool",
    "Tool",
    "ToolExecutor",
    "ToolNotFoundError",
    "ToolRegistry",
    "create_default_registry",
    "validate_arguments",
    "validate_schema",
]
