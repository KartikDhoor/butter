"""Command line interface entry point for Butter."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from butter import __version__
from butter.agent import Agent, AgentConfig
from butter.core import ToolCall, ToolResult
from butter.permissions import PermissionPolicy, WorkspaceGuard
from butter.providers.base import Provider
from butter.providers.ollama import (
    OllamaConnectionError,
    OllamaModelNotFoundError,
    OllamaProvider,
)
from butter.tools import ToolExecutor, create_default_registry

DEFAULT_MODEL = "qwen2.5-coder:3b"


def create_parser() -> argparse.ArgumentParser:
    """Create command line argument parser for Butter."""
    parser = argparse.ArgumentParser(
        prog="butter",
        description="Butter: terminal-based AI coding agent built for ordinary hardware.",
    )
    parser.add_argument(
        "--version",
        action="version",
        version=f"butter {__version__}",
        help="Show Butter version and exit.",
    )
    parser.add_argument(
        "--model",
        default=DEFAULT_MODEL,
        help=f"Ollama model identifier to use (default: {DEFAULT_MODEL}).",
    )
    parser.add_argument(
        "--workspace",
        default=None,
        help="Workspace root path (default: current working directory).",
    )
    parser.add_argument(
        "task",
        nargs="?",
        default=None,
        help="Single task description to execute. If omitted or 'chat', enters interactive mode.",
    )
    return parser


def format_tool_activity(call: ToolCall, result: ToolResult) -> str:
    """Format a one-line summary of tool execution for transparent display."""
    args_items = [f"{k}={v!r}" for k, v in call.arguments.items()]
    args_str = ", ".join(args_items)
    header = f"[tool] {call.name}({args_str})"

    if not result.ok:
        first_line = result.output.splitlines()[0] if result.output else "Unknown error"
        summary = f"       -> [error] {first_line[:80]}"
    else:
        lines = len(result.output.splitlines())
        chars = len(result.output)
        trunc = (
            f", truncated from {result.truncated_from}"
            if result.truncated_from
            else ""
        )
        summary = f"       -> ok ({lines} lines, {chars} chars{trunc})"

    return f"\n{header}\n{summary}"


def print_tool_activity(call: ToolCall, result: ToolResult) -> None:
    """Print tool activity callback during agent execution."""
    print(format_tool_activity(call, result))


def build_agent(
    model: str = DEFAULT_MODEL,
    workspace_path: Path | None = None,
    provider: Provider | None = None,
) -> Agent:
    """Assemble the full Butter runtime stack."""
    ws = (workspace_path or Path.cwd()).resolve()
    guard = WorkspaceGuard(root=ws)
    registry = create_default_registry(guard=guard)
    policy = PermissionPolicy()
    executor = ToolExecutor(registry=registry, policy=policy, guard=guard)
    active_provider = provider if provider is not None else OllamaProvider(model=model)
    return Agent(
        provider=active_provider,
        executor=executor,
        config=AgentConfig(),
        workspace_root=guard.root,
    )


def run_single_task(agent: Agent, task: str) -> int:
    """Run a single task non-interactively and print the result."""
    try:
        result = agent.run(task, reset=True, on_tool_activity=print_tool_activity)
        print(f"\n{result.text}")
        return 0 if result.finish_reason != "stuck" else 1
    except (OllamaConnectionError, OllamaModelNotFoundError) as exc:
        print(f"\n{exc}", file=sys.stderr)
        return 1
    except Exception as exc:
        print(f"\nError: {exc}", file=sys.stderr)
        return 1


def run_interactive_chat(agent: Agent) -> int:
    """Run interactive chat session reading from stdin."""
    print(
        f"Butter v{__version__} | model: {agent.provider.name} | "
        f"workspace: {agent.workspace_root.as_posix()}"
    )
    print("Type a prompt to begin, or 'exit' / Ctrl+C to quit.\n")

    while True:
        try:
            user_input = input("butter> ").strip()
        except (KeyboardInterrupt, EOFError):
            print("\nExiting Butter.")
            break

        if not user_input:
            continue

        if user_input.lower() in ("exit", "quit", "/exit", "/quit"):
            print("Goodbye!")
            break

        try:
            result = agent.run(
                user_input, reset=False, on_tool_activity=print_tool_activity
            )
            print(f"\n{result.text}\n")
        except (OllamaConnectionError, OllamaModelNotFoundError) as exc:
            print(f"\n{exc}\n", file=sys.stderr)
        except Exception as exc:
            print(f"\nError: {exc}\n", file=sys.stderr)

    return 0


def main(argv: list[str] | None = None) -> int:
    """Main CLI entry point."""
    parser = create_parser()
    args = parser.parse_args(argv)

    ws_path = Path(args.workspace).resolve() if args.workspace else None
    agent = build_agent(model=args.model, workspace_path=ws_path)

    if args.task and args.task.strip().lower() != "chat":
        return run_single_task(agent, args.task)

    return run_interactive_chat(agent)


if __name__ == "__main__":
    sys.exit(main())
