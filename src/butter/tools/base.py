"""Base class and interface for Butter tools."""

from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Any

from butter.core import Risk, ToolResult
from butter.tools.validator import validate_arguments


class Tool(ABC):
    """Abstract base class for all Butter agent tools.

    Per Part 1 P2 ('small-model honesty') and Part 3 Section 8:
    - Every tool provides both full and short descriptions.
    - Every tool declares its risk level (Risk enum).
    - Every tool provides a JSON Schema subset for its parameters.
    - Every tool declares a hard output cap (max_output_chars).
    - Subclasses implement execute(args, context) -> ToolResult.
    """

    name: str
    description: str
    description_short: str
    risk: Risk
    parameters: dict[str, Any]
    max_output_chars: int = 6000
    untrusted_output: bool | None = None
    """None derives untrusted output from the risk class; False opts out."""

    def __init__(
        self,
        name: str | None = None,
        description: str | None = None,
        description_short: str | None = None,
        risk: Risk | None = None,
        parameters: dict[str, Any] | None = None,
        max_output_chars: int | None = None,
    ) -> None:
        if name is not None:
            self.name = name
        if description is not None:
            self.description = description
        if description_short is not None:
            self.description_short = description_short
        if risk is not None:
            self.risk = risk
        if parameters is not None:
            self.parameters = parameters
        elif not hasattr(self, "parameters"):
            self.parameters = {"type": "object", "properties": {}}
        if max_output_chars is not None:
            self.max_output_chars = max_output_chars

        self._validate_definition()

    def _validate_definition(self) -> None:
        """Validate that all required tool metadata is present and conformant."""
        if not hasattr(self, "name") or not isinstance(self.name, str) or not self.name.strip():
            raise ValueError("Tool must declare a non-empty string 'name'")

        if (
            not hasattr(self, "description")
            or not isinstance(self.description, str)
            or not self.description.strip()
        ):
            raise ValueError(
                f"Tool '{self.name}' must declare a non-empty full 'description'"
            )

        if (
            not hasattr(self, "description_short")
            or not isinstance(self.description_short, str)
            or not self.description_short.strip()
        ):
            raise ValueError(
                f"Tool '{self.name}' must declare a non-empty 'description_short' "
                "(required for small-model honesty)"
            )

        if not hasattr(self, "risk") or not isinstance(self.risk, Risk):
            raise TypeError(
                f"Tool '{self.name}' must declare 'risk' as an instance of core.Risk"
            )

        if not hasattr(self, "parameters") or not isinstance(self.parameters, dict):
            raise TypeError(
                f"Tool '{self.name}' must declare 'parameters' as a JSON schema dict"
            )

        if (
            not hasattr(self, "max_output_chars")
            or not isinstance(self.max_output_chars, int)
            or self.max_output_chars <= 0
        ):
            raise ValueError(
                f"Tool '{self.name}' must declare a positive integer 'max_output_chars' "
                "(hard output cap)"
            )

    @property
    def hard_output_cap(self) -> int:
        """Alias for max_output_chars."""
        return self.max_output_chars

    @property
    def untrusted(self) -> bool:
        """Return True when a successful result must be wrapped as untrusted data.

        Network tools are untrusted by default (Part 2 T8, Part 3 19.3). Set
        `untrusted_output = False` on a tool that returns trusted text.
        """
        if self.untrusted_output is not None:
            return self.untrusted_output
        return self.risk == Risk.NETWORK

    @property
    def schema(self) -> dict[str, Any]:
        """Alias for parameters schema."""
        return self.parameters

    def validate_args(self, args: dict[str, Any]) -> None:
        """Validate supplied arguments against this tool's parameter schema.

        Raises:
            SchemaValidationError: If args do not conform to parameters.
        """
        validate_arguments(self.parameters, args)

    @abstractmethod
    def execute(self, args: dict[str, Any], context: Any = None) -> ToolResult:
        """Execute the tool with validated arguments.

        Args:
            args: Validated arguments dictionary.
            context: Optional ToolContext (workspace guard, session state, etc.).

        Returns:
            ToolResult containing execution success, output, and metadata.
        """
        ...

    def to_ollama_tool(self, compact: bool = False) -> dict[str, Any]:
        """Format the tool specification for Ollama/OpenAI-compatible tool calling."""
        desc = self.description_short if compact else self.description
        params: dict[str, Any] = self.parameters
        if compact and isinstance(params, dict) and isinstance(params.get("properties"), dict):
            compact_props: dict[str, Any] = {}
            for prop_name, prop_schema in params["properties"].items():
                if isinstance(prop_schema, dict):
                    compact_props[prop_name] = {
                        k: v for k, v in prop_schema.items() if k != "description"
                    }
                else:
                    compact_props[prop_name] = prop_schema
            params = {**params, "properties": compact_props}
        return {
            "type": "function",
            "function": {
                "name": self.name,
                "description": desc,
                "parameters": params,
            },
        }

    def __repr__(self) -> str:
        return f"<Tool {self.name} risk={self.risk.value} cap={self.max_output_chars}>"
