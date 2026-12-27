"""Butter tool framework, registry, schema validation, and execution pipeline."""

from butter.tools.backups import BackupEntry, BackupStore
from butter.tools.base import Tool
from butter.tools.executor import AuditEntry, ToolExecutor
from butter.tools.fetch_url import FetchUrlTool
from butter.tools.fs_write import EditFileTool, WriteFileTool
from butter.tools.hints import (
    DEFAULT_ERROR_HINTS,
    ErrorHintRule,
    find_error_hint,
    inject_error_hint,
)
from butter.tools.memory import MemoryTool, migrate_legacy_memory
from butter.tools.outline import FileOutlineTool
from butter.tools.plan_state import PlanItem, TaskChecklist
from butter.tools.read_tools import (
    ListFilesTool,
    ReadFileTool,
    SearchFilesTool,
    create_default_registry,
)
from butter.tools.registry import (
    MAX_BUILTIN_TOOLS,
    MAX_MCP_TOOLS,
    MAX_TOTAL_TOOLS,
    DuplicateToolError,
    ToolNotFoundError,
    ToolRegistry,
)
from butter.tools.repair import DEFAULT_ALIAS_MAP, repair_tool_arguments
from butter.tools.shell import BUILTIN_DENYLIST_RULES, CommandDenylist, RunCommandTool
from butter.tools.staleness import READ_STAMPS, FileStampRegistry
from butter.tools.validator import (
    SchemaValidationError,
    validate_arguments,
    validate_schema,
)
from butter.tools.web_search import WebSearchTool

__all__ = [
    "AuditEntry",
    "BackupEntry",
    "BackupStore",
    "BUILTIN_DENYLIST_RULES",
    "CommandDenylist",
    "DEFAULT_ALIAS_MAP",
    "DEFAULT_ERROR_HINTS",
    "DuplicateToolError",
    "EditFileTool",
    "ErrorHintRule",
    "FetchUrlTool",
    "FileOutlineTool",
    "FileStampRegistry",
    "ListFilesTool",
    "MemoryTool",
    "MAX_BUILTIN_TOOLS",
    "MAX_MCP_TOOLS",
    "MAX_TOTAL_TOOLS",
    "migrate_legacy_memory",
    "PlanItem",
    "READ_STAMPS",
    "ReadFileTool",
    "RunCommandTool",
    "SchemaValidationError",
    "SearchFilesTool",
    "TaskChecklist",
    "Tool",
    "ToolExecutor",
    "ToolNotFoundError",
    "ToolRegistry",
    "WebSearchTool",
    "WriteFileTool",
    "create_default_registry",
    "find_error_hint",
    "inject_error_hint",
    "repair_tool_arguments",
    "validate_arguments",
    "validate_schema",
]
