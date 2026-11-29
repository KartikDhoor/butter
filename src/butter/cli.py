"""Command line interface entry point for Butter."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from butter import __version__
from butter.agent import Agent, AgentConfig
from butter.core import Message, ToolCall, ToolResult
from butter.permissions import PermissionPolicy, WorkspaceGuard
from butter.providers.base import Provider
from butter.providers.ollama import (
    OllamaConnectionError,
    OllamaModelNotFoundError,
    OllamaProvider,
)
from butter.session import SessionCorruptionError, SessionStore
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
        "--new",
        action="store_true",
        help="Start a new chat session instead of resuming the most recent one.",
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


def run_interactive_chat(
    agent: Agent,
    session_store: SessionStore | None = None,
    new_session: bool = False,
) -> int:
    """Run interactive chat session reading from stdin with session persistence."""
    store = session_store or SessionStore(workspace=agent.workspace_root)
    session_id: str
    session_status: str

    if new_session:
        session_id = store.create_session_id()
        agent.messages = []
        session_status = f"Started new session {session_id}."
    else:
        recent_id = store.get_most_recent_session_id()
        if recent_id:
            try:
                loaded_messages, was_truncated = store.load_with_budget(recent_id)
                agent.messages = loaded_messages
                session_id = recent_id
                trunc_note = (
                    " (earlier history truncated to context budget)"
                    if was_truncated
                    else ""
                )
                session_status = (
                    f"Resumed session {session_id} ({len(loaded_messages)} messages){trunc_note}."
                )
            except SessionCorruptionError as err:
                session_id = store.create_session_id()
                agent.messages = []
                session_status = (
                    f"Warning: could not load previous session ({err}). "
                    f"Started new session {session_id}."
                )
        else:
            session_id = store.create_session_id()
            agent.messages = []
            session_status = f"Started new session {session_id}."

    print(
        f"Butter v{__version__} | model: {agent.provider.name} | "
        f"workspace: {agent.workspace_root.as_posix()}"
    )
    print(f"[session] {session_status}")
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
            # Ensure system prompt is present when resuming
            if agent.messages and agent.messages[0].role != "system":
                agent.messages.insert(
                    0, Message(role="system", content=agent.build_system_prompt())
                )

            result = agent.run(
                user_input, reset=False, on_tool_activity=print_tool_activity
            )
            print(f"\n{result.text}\n")
            # Save session crash-safely after every turn
            store.save(session_id, agent.messages)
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

    return run_interactive_chat(agent, new_session=args.new)


if __name__ == "__main__":
    sys.exit(main())
