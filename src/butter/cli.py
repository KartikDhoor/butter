"""Command line interface entry point for Butter."""

from __future__ import annotations

import argparse
import getpass
import importlib
import json
import os
import sys
import threading
import time
import tomllib
import traceback
from collections.abc import Callable
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, TextIO
from urllib.parse import urlparse

import httpx

from butter import __version__
from butter.agent import (
    Agent,
    AgentConfig,
    compact_messages,
    compute_context_budget,
    format_context_table,
)
from butter.config import LoadedConfig, format_config_table, load_config
from butter.core import Message, ToolCall, ToolResult
from butter.errors import classify, format_user_error, get_exit_code
from butter.health.doctor import doctor_exit_code, run_doctor
from butter.health.ladder import LoopBreaker, RepairLadder
from butter.health.ledger import FailureLedger
from butter.mcp import McpManager, save_mcp_selection
from butter.memory import (
    MAX_EXPORT_TOKENS,
    MarkdownMemoryStore,
    MemoryError,
    MemoryIndex,
    export_continue_rules,
    find_prune_items,
    footer_warning,
    normalize_fact,
    soft_cap_warning,
    union_tags,
)
from butter.permissions import (
    NeedsAsk,
    PathEscape,
    PermissionEngine,
    PermissionMode,
    PermissionPolicy,
    PromptChoice,
    WorkspaceGuard,
    prompt_user_permission,
)
from butter.planner import (
    PlannerRuntime,
    format_plan_panel,
    list_plans,
    load_plan,
    planner_runtime_from_config,
    revalidate,
    save_plan,
)
from butter.providers import (
    DEFAULT_LOCAL_OPENAI_BASE_URL,
    PRESET_ALIASES,
    PRESETS,
    AuthError,
    LlamaServerError,
    LlamaServerManager,
    LlamaServerMissing,
    LlamaSettings,
    ModelEntry,
    ModelRegistry,
    OpenAICompatProvider,
    default_base_url,
    default_model,
    format_model_table,
    is_openai_compat_provider,
    key_env_var,
    lookup_preset,
    requires_api_key,
    resolve_api_key,
    run_tool_call_self_test,
    suggest_models,
    tune_model,
)
from butter.providers.base import Provider, ProviderError
from butter.providers.capability import detect_vram_mb
from butter.providers.models import (
    ChecksumError,
    DiskSpaceError,
    DownloadError,
    GGUFSanityError,
    ModelError,
    check_disk_space,
    download_file,
    format_download_prompt,
    parse_model_spec,
    prepare_repo_plan,
    prepare_url_plan,
    register_downloaded,
)
from butter.providers.ollama import (
    OllamaConnectionError,
    OllamaModelNotFoundError,
    OllamaProvider,
)
from butter.rules import RulesLoader, format_rules_report
from butter.session import (
    AuditLogger,
    SessionCorruptionError,
    SessionStore,
    SessionSummary,
    estimate_history_chars,
)
from butter.session.audit import mask_secrets, mask_value
from butter.session.jsonl import SessionLoadResult
from butter.session.store import same_workspace
from butter.tools import (
    BackupStore,
    EditFileTool,
    FetchUrlTool,
    FileOutlineTool,
    MemoryTool,
    RunCommandTool,
    ToolExecutor,
    WebSearchTool,
    WriteFileTool,
    create_default_registry,
    migrate_legacy_memory,
)
from butter.tools.net_guard import Resolver, build_guarded_transport
from butter.ui import (
    ContextNotice,
    Event,
    PromptInput,
    RichRenderer,
    SlashCommandRegistry,
    ThinkingDelta,
    ToolFinished,
    format_status_footer,
)
from butter.ui.editor_context import (
    EDITOR_CONTEXT_RELATIVE,
    apply_editor_context,
    read_editor_context,
)
from butter.ui.events import format_tool_activity
from butter.usage import (
    UsageFooter,
    UsageLedger,
    format_budget_status,
    format_usage_report,
)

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
        "--provider",
        default=None,
        help="Provider backend ('ollama', 'gemini', or 'openai'; default: ollama).",
    )
    parser.add_argument(
        "--base-url",
        default=None,
        help="Custom OpenAI-compatible base URL (e.g. http://localhost:11434/v1).",
    )
    parser.add_argument(
        "--ollama-url",
        default=None,
        help="Ollama base URL (default: http://localhost:11434).",
    )
    parser.add_argument(
        "--no-web",
        action="store_true",
        default=None,
        help="Disable network tools for this session.",
    )
    parser.add_argument(
        "--offline",
        action="store_true",
        default=None,
        help="Disable network tools and refuse any non-local provider.",
    )
    parser.add_argument(
        "--verbose",
        action="store_true",
        help="Show raw tool-call JSON and error tracebacks (secrets are masked).",
    )
    parser.add_argument(
        "--model",
        default=None,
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
        "--resume",
        nargs="?",
        const="",
        default=None,
        metavar="ID",
        help="Resume the latest session here, or this id (unique prefix allowed).",
    )
    parser.add_argument(
        "--mode",
        choices=["ask", "plan", "trusted", "locked"],
        default=None,
        help="Permission mode for the session (default: ask).",
    )
    parser.add_argument(
        "--plain",
        action="store_true",
        default=False,
        help="Disable Rich TUI panels and colors (plain text output).",
    )
    parser.add_argument(
        "--profile",
        action="store_true",
        default=False,
        help="Print startup and execution phase timings to stderr.",
    )
    parser.add_argument(
        "--file",
        default=None,
        metavar="PATH",
        help="Attach a workspace file as editor context for the task or first prompt.",
    )
    parser.add_argument(
        "--selection",
        default=None,
        metavar="TEXT",
        help="Attach selected editor text as context for the task or first prompt.",
    )
    parser.add_argument(
        "--attach-file",
        nargs="+",
        dest="attach_files",
        default=None,
        metavar="FILE",
        help="Attach one or more files (text, code, PDF, DOCX, XLSX, image) via attachment store.",
    )
    parser.add_argument(
        "--rebuild",
        action="store_true",
        default=False,
        help="Delete and rebuild .butter/index.db from files (with 'butter reindex').",
    )
    parser.add_argument(
        "--no-memory-inject",
        dest="memory_inject",
        action="store_false",
        default=None,
        help="Disable automatic memory injection into the prompt.",
    )
    parser.add_argument(
        "--attach",
        nargs="?",
        const="true",
        default=None,
        metavar="URL",
        help=(
            "Attach to a running llama-server instead of starting one "
            "(no URL = http://127.0.0.1:8080/v1)."
        ),
    )
    parser.add_argument(
        "--models-dir",
        default=None,
        metavar="PATH",
        help="Folder for downloaded GGUF models (default: ~/.butter/models).",
    )
    parser.add_argument(
        "--quick",
        action="store_true",
        default=False,
        help="Run only the quick doctor checks (used by /doctor).",
    )
    parser.add_argument(
        "--csv",
        action="store_true",
        default=False,
        help="Export usage events as CSV (with 'butter usage').",
    )
    parser.add_argument(
        "--week",
        action="store_true",
        default=False,
        help="Show the rolling 7-day usage window (with 'butter usage').",
    )
    parser.add_argument(
        "--by-stage",
        action="store_true",
        default=False,
        help="Group usage by stage and actor (with 'butter usage').",
    )
    parser.add_argument(
        "--out",
        default=None,
        metavar="PATH",
        help="Write the CSV export to PATH (with 'butter usage --csv').",
    )
    parser.add_argument(
        "--write-config",
        default=None,
        metavar="DIR",
        help="Write SearXNG settings.yml to DIR (with 'butter search setup').",
    )
    parser.add_argument(
        "--continue",
        dest="continue_export",
        action="store_true",
        default=False,
        help="Write the Continue rules export (with 'butter memory export').",
    )
    parser.add_argument(
        "task",
        nargs="?",
        default=None,
        help="Single task description to execute. If omitted or 'chat', enters interactive mode.",
    )
    parser.add_argument(
        "extra",
        nargs="*",
        default=[],
        help=argparse.SUPPRESS,
    )
    return parser


MAX_EDITOR_FILE_CHARS = 20_000


def load_editor_context(
    workspace_root: Path,
    file_path: str | None,
    selection: str | None,
) -> str:
    """Build a prompt context block from --file and/or --selection.

    The file path is confined to the workspace. Raises ValueError with a short
    user-facing message when the input cannot be used.
    """
    if not file_path and not selection:
        return ""
    guard = WorkspaceGuard(workspace_root)
    sections: list[str] = ["## Editor context"]
    if file_path:
        try:
            resolved = guard.resolve_inside(file_path)
        except PathEscape as exc:
            raise ValueError(
                f"--file path '{file_path}' is outside the workspace '{guard.root}'."
            ) from exc
        if not resolved.exists():
            raise ValueError(f"--file path not found: '{file_path}'.")
        if not resolved.is_file():
            raise ValueError(f"--file path is not a file: '{file_path}'.")
        try:
            raw = resolved.read_bytes()
        except OSError as exc:
            raise ValueError(f"Cannot read --file '{file_path}': {exc}") from exc
        if b"\x00" in raw:
            raise ValueError(f"--file '{file_path}' looks like a binary file.")
        try:
            content = raw.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise ValueError(f"--file '{file_path}' is not valid UTF-8 text.") from exc
        rel = resolved.relative_to(guard.root).as_posix()
        if len(content) > MAX_EDITOR_FILE_CHARS:
            content = (
                content[:MAX_EDITOR_FILE_CHARS]
                + f"\n[truncated to first {MAX_EDITOR_FILE_CHARS} characters]"
            )
        sections.append(f"File: {rel}\n```\n{content}\n```")
    if selection:
        sections.append(f"Selected text:\n```\n{selection}\n```")
    return "\n\n".join(sections)


class TerminalStreamRenderer:
    """Coordinates token-by-token streaming and clean tool activity interleaving."""

    def __init__(
        self,
        stdout: Any = None,
        verbose: bool = False,
        extra_secrets: tuple[str, ...] = (),
    ) -> None:
        self.stdout = stdout if stdout is not None else sys.stdout
        self.verbose = verbose
        self.extra_secrets = extra_secrets
        self.streamed_any_text = False
        self.cursor_at_start_of_line = True

    def on_delta(self, delta: str) -> None:
        """Stream a token delta to stdout."""
        if delta:
            self.stdout.write(delta)
            self.stdout.flush()
            self.streamed_any_text = True
            self.cursor_at_start_of_line = delta.endswith("\n")

    def on_tool_activity(self, call: ToolCall, result: ToolResult) -> None:
        """Display tool activity cleanly without colliding with streamed tokens."""
        if self.verbose:
            raw = mask_value(
                {"id": call.id, "name": call.name, "arguments": call.arguments},
                self.extra_secrets,
            )
            self.stdout.write(
                f"[verbose] raw tool call: {json.dumps(raw, ensure_ascii=False)}\n"
            )
            self.stdout.flush()

        if not self.cursor_at_start_of_line:
            self.stdout.write("\n")
            self.stdout.flush()
            self.cursor_at_start_of_line = True

        formatted = mask_secrets(format_tool_activity(call, result), self.extra_secrets)
        self.stdout.write(f"{formatted}\n")
        self.stdout.flush()
        self.cursor_at_start_of_line = True

    def end_turn(self, result_text: str = "") -> None:
        """Ensure clean spacing at the conclusion of the response."""
        if self.streamed_any_text:
            if not self.cursor_at_start_of_line:
                self.stdout.write("\n")
                self.stdout.flush()
                self.cursor_at_start_of_line = True
        elif result_text:
            self.stdout.write(f"\n{result_text}\n")
            self.stdout.flush()
            self.cursor_at_start_of_line = True

    def on_cancel(self) -> None:
        """Handle cancellation mid-generation cleanly."""
        if not self.cursor_at_start_of_line:
            self.stdout.write("\n")
            self.stdout.flush()
            self.cursor_at_start_of_line = True
        self.stdout.write("\n[Generation cancelled by user]\n")
        self.stdout.flush()
        self.cursor_at_start_of_line = True

    def on_event(self, event: Event) -> None:
        """Render an EventBus event using the plain terminal format."""
        if isinstance(event, ThinkingDelta):
            self.on_delta(event.text)
        elif isinstance(event, ToolFinished):
            self.on_tool_activity(event.call, event.result)
        elif isinstance(event, ContextNotice):
            if not self.cursor_at_start_of_line:
                self.stdout.write("\n")
                self.cursor_at_start_of_line = True
            self.stdout.write(f"\n[context] {event.message}\n")
            self.stdout.flush()
            self.cursor_at_start_of_line = True


def print_tool_activity(call: ToolCall, result: ToolResult) -> None:
    """Print tool activity callback during agent execution."""
    print(format_tool_activity(call, result))


def build_provider(
    provider_name: str,
    model: str,
    base_url: str | None = None,
    audit_logger: AuditLogger | None = None,
    api_key_override: str | None = None,
    ollama_url: str | None = None,
) -> Provider:
    """Construct a provider adapter for `provider_name` and `model`."""
    pname = provider_name.strip().lower()
    preset = lookup_preset(model, pname)
    if is_openai_compat_provider(pname):
        resolved_key = resolve_api_key(pname)
        api_key = api_key_override or resolved_key.api_key
        if api_key and audit_logger is not None:
            audit_logger.register_secret(api_key)
        if resolved_key.warning and api_key_override is None:
            print(f"[provider] WARNING: {resolved_key.warning}", file=sys.stderr)
        if requires_api_key(pname) and not api_key:
            env_var = key_env_var(pname)
            raise AuthError(
                f"No API key found for provider '{pname}'. Set {env_var}, "
                "store it in the OS keyring under service 'butter', or add "
                f"api_key under [providers.{pname}] in ~/.butter/config.toml."
            )
        return OpenAICompatProvider(
            model=model,
            base_url=(
                base_url
                or default_base_url(pname)
                or DEFAULT_LOCAL_OPENAI_BASE_URL
            ),
            name=pname,
            api_key=api_key or "ollama",
            num_ctx=preset.num_ctx,
            temperature=preset.temperature,
            max_output=preset.max_output,
            short_descriptions=preset.short_descriptions,
        )
    return OllamaProvider(
        model=model,
        base_url=ollama_url or "http://localhost:11434",
        num_ctx=preset.num_ctx,
        temperature=preset.temperature,
        keep_alive=preset.keep_alive,
        short_descriptions=preset.short_descriptions,
    )


def build_agent(
    model: str = DEFAULT_MODEL,
    workspace_path: Path | None = None,
    provider: Provider | None = None,
    policy: PermissionPolicy | PermissionEngine | None = None,
    prompt_fn: Callable[[NeedsAsk], PromptChoice] | None = prompt_user_permission,
    audit_logger: AuditLogger | None = None,
    mode: PermissionMode = "ask",
    rules_loader: RulesLoader | None = None,
    provider_name: str = "ollama",
    base_url: str | None = None,
    offline: bool = False,
    no_web: bool = False,
    ollama_url: str | None = None,
    search_backend: str = "",
    tavily_api_key: str = "",
    exa_api_key: str = "",
    memory_inject: bool = True,
    memory_max_inject: int = 3,
    memory_floor: float = 0.0,
    memory_soft_cap: int = 200,
    edit_fuzzy_threshold: float = 0.90,
    api_key: str | None = None,
    health_ladder: bool = True,
    server: LlamaServerManager | None = None,
    config_snapshot: Any = None,
    usage_ledger: UsageLedger | None = None,
) -> Agent:
    """Assemble the full Butter runtime stack."""
    ws = (workspace_path or Path.cwd()).resolve()
    guard = WorkspaceGuard(root=ws)
    registry = create_default_registry(guard=guard)
    registry.register(FileOutlineTool(guard=guard))
    backup_store = BackupStore(workspace_root=ws)
    registry.register(WriteFileTool(guard=guard, backup_store=backup_store))
    registry.register(
        EditFileTool(
            guard=guard,
            backup_store=backup_store,
            fuzzy_threshold=edit_fuzzy_threshold,
        )
    )
    registry.register(RunCommandTool(guard=guard))
    mem_store = MarkdownMemoryStore(ws)
    mem_index = MemoryIndex(mem_store)
    _migrated_count, migration_note = migrate_legacy_memory(mem_store)
    if migration_note:
        print(f"[memory] {migration_note}")
        mem_index.reindex()
    registry.register(MemoryTool(store=mem_store, index=mem_index))
    active_policy: PermissionPolicy | PermissionEngine = (
        policy if policy is not None else PermissionEngine(mode=mode)
    )
    active_logger = audit_logger if audit_logger is not None else AuditLogger(workspace_root=ws)
    for search_secret in (tavily_api_key, exa_api_key):
        if search_secret:
            active_logger.register_secret(search_secret)
    registry.register(
        WebSearchTool(
            search_backend=search_backend,
            tavily_api_key=tavily_api_key,
            exa_api_key=exa_api_key,
        )
    )
    registry.register(FetchUrlTool())
    ledger = FailureLedger(ws)
    ladder = RepairLadder(guard=guard) if health_ladder else None
    resolved_provider_name = provider.name if provider is not None else provider_name
    preset = lookup_preset(model, resolved_provider_name)
    active_provider: Provider = provider if provider is not None else build_provider(
        provider_name,
        model,
        base_url=base_url,
        audit_logger=active_logger,
        api_key_override=api_key,
        ollama_url=ollama_url,
    )
    executor = ToolExecutor(
        registry=registry,
        policy=active_policy,
        guard=guard,
        prompt_fn=prompt_fn,
        audit_logger=active_logger,
        ladder=ladder,
        ledger=ledger,
    )

    def _recover_provider(_exc: BaseException) -> bool:
        if server is None or server.attach_mode or provider is not None:
            return False
        if server.is_alive():
            return False
        try:
            server.recover()
        except Exception:
            return False
        nonlocal active_provider
        active_provider = build_provider(
            provider_name,
            model,
            base_url=server.base_url,
            audit_logger=active_logger,
            api_key_override=server.api_key or None,
            ollama_url=ollama_url,
        )
        return True
    active_rules = (
        rules_loader if rules_loader is not None else RulesLoader(workspace_root=guard.root)
    )
    mcp_mgr = McpManager(workspace_root=guard.root, offline=offline, no_web=no_web)
    mcp_mgr.start_all(registry)
    return Agent(
        provider=active_provider,
        executor=executor,
        config=AgentConfig(
            context_window_tokens=preset.num_ctx,
            short_descriptions=preset.short_descriptions,
            preset_name=preset.name,
            offline=offline,
            no_web=no_web,
            memory_inject=memory_inject,
            memory_max_inject=memory_max_inject,
            memory_floor=memory_floor,
            memory_soft_cap=memory_soft_cap,
        ),
        workspace_root=guard.root,
        rules_loader=active_rules,
        mcp_manager=mcp_mgr,
        loop_breaker=LoopBreaker(),
        failure_ledger=ledger,
        audit_logger=active_logger,
        on_provider_unavailable=_recover_provider,
        usage_ledger=usage_ledger,
    )


def _provider_secrets(agent: Agent) -> tuple[str, ...]:
    """Return secret values held by the provider or tools that must be masked in CLI output."""
    secrets: list[str] = []
    key = getattr(agent.provider, "api_key", None)
    if isinstance(key, str) and key and key != "ollama":
        secrets.append(key)
    for tool in agent.executor.registry.list_tools():
        for secret in getattr(tool, "secrets", ()) or ():
            if isinstance(secret, str) and secret and secret not in secrets:
                secrets.append(secret)
    return tuple(secrets)


def run_single_task(
    agent: Agent, task: str, verbose: bool = False, reset: bool = True
) -> int:
    """Run a single task non-interactively with streaming output."""
    secrets = _provider_secrets(agent)
    renderer = TerminalStreamRenderer(verbose=verbose, extra_secrets=secrets)
    cancel_event = threading.Event()
    unsub = agent.event_bus.subscribe(renderer.on_event)
    try:
        result = agent.run(
            task,
            reset=reset,
            cancel_event=cancel_event,
        )
        renderer.end_turn(result.text)
        usage_text, _level = usage_footer_suffix(agent)
        if usage_text:
            print(usage_text)
        return 0 if result.finish_reason != "stuck" else 1
    except KeyboardInterrupt:
        cancel_event.set()
        renderer.on_cancel()
        return 130
    except (OllamaConnectionError, OllamaModelNotFoundError, ProviderError) as exc:
        msg = format_user_error(exc, workspace_root=agent.workspace_root, extra_secrets=secrets)
        print(f"\n{msg}", file=sys.stderr)
        if verbose:
            print(mask_secrets(traceback.format_exc(), secrets), file=sys.stderr)
        return get_exit_code(exc)
    except Exception as exc:
        msg = format_user_error(exc, workspace_root=agent.workspace_root, extra_secrets=secrets)
        print(f"\n{msg}", file=sys.stderr)
        if verbose:
            print(mask_secrets(traceback.format_exc(), secrets), file=sys.stderr)
        return get_exit_code(exc)
    finally:
        unsub()


def handle_undo_command(
    backup_store: BackupStore,
    input_fn: Callable[[str], str] | None = None,
    output: TextIO | None = None,
) -> bool:
    """Preview the latest backup diff and restore it after user confirmation."""
    out = output if output is not None else sys.stdout
    read_input = input_fn if input_fn is not None else input
    preview = backup_store.preview_restore_latest()
    if preview is None:
        out.write("Nothing to undo (backup stack is empty).\n")
        out.flush()
        return False

    entry, diff_text = preview
    out.write(
        f"\n[undo] Target: {entry.target_path} (from {entry.tool_name}, backup #{entry.id})\n"
        f"{diff_text}\n"
    )
    out.flush()

    try:
        answer = read_input("Restore this backup? [y/n]: ").strip().lower()
    except (KeyboardInterrupt, EOFError):
        answer = "n"

    if answer in ("y", "yes"):
        backup_store.restore_latest()
        out.write(f"[undo] Restored {entry.target_path} (backup #{entry.id}).\n")
        out.flush()
        return True

    out.write("[undo] Cancelled.\n")
    out.flush()
    return False


def handle_undo_task_command(
    backup_store: BackupStore,
    task_id: str | None = None,
    input_fn: Callable[[str], str] | None = None,
    output: TextIO | None = None,
) -> bool:
    """Preview and revert every change of one task after confirmation (Session 7.11)."""
    out = output if output is not None else sys.stdout
    read_input = input_fn if input_fn is not None else input
    resolved_id = task_id or backup_store.last_task_id
    if resolved_id is None or not backup_store.task_entries(resolved_id):
        out.write("Nothing to undo for this task.\n")
        out.flush()
        return False

    preview = backup_store.preview_restore_task(resolved_id)
    if preview is None:
        out.write(f"Nothing to undo for task {resolved_id}.\n")
        out.flush()
        return False
    diff_text, skipped = preview

    out.write(f"\n[undo] Task {resolved_id}\n{diff_text}\n")
    if skipped:
        out.write(
            "[undo] WARNING: these files changed on disk after the task and will "
            f"be skipped: {', '.join(skipped)}\n"
        )
    out.flush()

    try:
        answer = read_input("Revert this task? [y/n]: ").strip().lower()
    except (KeyboardInterrupt, EOFError):
        answer = "n"

    if answer in ("y", "yes"):
        restored, skipped_after = backup_store.restore_task(resolved_id)
        out.write(f"[undo] Reverted {len(restored)} file(s) for task {resolved_id}.\n")
        if skipped_after:
            out.write(
                "[undo] Skipped (changed on disk): " + ", ".join(skipped_after) + "\n"
            )
        out.flush()
        return True

    out.write("[undo] Cancelled.\n")
    out.flush()
    return False


def handle_mode_command(
    agent: Agent,
    arg_str: str,
    output: TextIO | None = None,
    planner: PlannerRuntime | None = None,
) -> bool:
    """Display or switch the active session permission or planner mode."""
    out = output if output is not None else sys.stdout
    stripped = arg_str.strip()
    if stripped.lower() == "planner" or stripped.lower().startswith("planner "):
        if planner is None:
            out.write("[planner] The planner is not available in this session.\n")
            out.flush()
            return False
        value = stripped[len("planner") :].strip()
        ok, message = planner.set_mode(value)
        out.write(message + "\n")
        out.flush()
        return ok
    policy = agent.executor.policy
    if not isinstance(policy, PermissionEngine):
        out.write("[mode] Current policy does not support mode switching.\n")
        out.flush()
        return False

    target = arg_str.strip().lower()
    if not target:
        out.write(
            f"[mode] Current permission mode: {policy.mode} "
            "(available: ask, plan, trusted, locked).\n"
        )
        out.flush()
        return True

    try:
        policy.set_mode(target)  # type: ignore[arg-type]
    except ValueError as exc:
        out.write(f"[mode] {exc}\n")
        out.flush()
        return False

    note = " (read-only tools only)" if policy.mode == "plan" else ""
    out.write(f"[mode] Switched to '{policy.mode}' mode{note}.\n")
    out.flush()
    return True


def handle_planner_command(
    planner: PlannerRuntime | None,
    arg_str: str,
    output: TextIO | None = None,
) -> bool:
    """Run `/planner status|consent|revoke|preview|test`."""
    out = output if output is not None else sys.stdout
    if planner is None:
        out.write("[planner] The planner is not available in this session.\n")
        out.flush()
        return False
    subcmd, _, rest = arg_str.strip().partition(" ")
    sub = subcmd.strip().lower() or "status"
    if sub == "status":
        out.write(planner.status_text() + "\n")
        out.flush()
        return True
    if sub == "consent":
        out.write(planner.grant_consent() + "\n")
        out.flush()
        return True
    if sub == "revoke":
        out.write(planner.revoke() + "\n")
        out.flush()
        return True
    if sub == "preview":
        out.write(planner.preview_text(rest) + "\n")
        out.flush()
        return True
    if sub == "test":
        ok, message = planner.test_call()
        out.write(message + "\n")
        out.flush()
        return ok
    out.write(
        "[planner] Usage: /planner [status|consent|revoke|preview [task]|test]\n"
    )
    out.flush()
    return False


def handle_plan_command(
    planner: PlannerRuntime | None,
    arg_str: str,
    output: TextIO | None = None,
) -> bool:
    """Run `/plan`, `/plan history`, and `/plan edit <unit> [description]`."""
    out = output if output is not None else sys.stdout
    if planner is None:
        out.write("[plan] The planner is not available in this session.\n")
        out.flush()
        return False
    sub, _, rest = arg_str.strip().partition(" ")
    cmd = sub.strip().lower()
    if cmd == "history":
        entries = list_plans(planner.workspace_root)
        if not entries:
            out.write("[plan] No saved plans.\n")
        else:
            out.write("[plan] Saved plans:\n")
            for entry in entries:
                out.write(f"  - {entry}\n")
        out.flush()
        return True
    if cmd == "edit":
        parts = rest.strip().split(None, 1)
        if not parts:
            out.write("[plan] Usage: /plan edit <unit> [description]\n")
            out.flush()
            return False
        unit_id = parts[0]
        inline = parts[1] if len(parts) > 1 else ""
        active = planner.active_plan
        if active is None and planner.current_task_id:
            try:
                active = load_plan(
                    planner.workspace_root, planner.current_task_id, planner.guard
                )
            except (OSError, ValueError):
                active = None
        if active is None:
            out.write("[plan] No active plan to edit.\n")
            out.flush()
            return False
        if active.find(unit_id) is None:
            out.write(f"[plan] No unit with id '{unit_id}'.\n")
            out.flush()
            return False
        try:
            from butter.planner.approval import edit_unit_interactive

            candidate = edit_unit_interactive(
                active, unit_id, inline, input_fn=planner.input_fn
            )
        except (KeyError, ValueError) as exc:
            out.write(f"[plan] {exc}\n")
            out.flush()
            return False
        checked, errors = revalidate(
            candidate,
            planner.guard,
            max_files_per_unit=planner.max_files_per_unit,
        )
        if errors:
            out.write("[plan] Edit rejected: " + "; ".join(errors) + "\n")
            out.flush()
            return False
        save_plan(planner.workspace_root, checked, planner.current_task_id)
        planner.active_plan = checked
        out.write(f"[plan] Unit '{unit_id}' updated and re-validated.\n")
        out.flush()
        return True
    active = planner.active_plan
    if active is None and planner.current_task_id:
        try:
            active = load_plan(
                planner.workspace_root, planner.current_task_id, planner.guard
            )
        except (OSError, ValueError):
            active = None
    if active is None:
        out.write("[plan] No active plan.\n")
    else:
        out.write(
            format_plan_panel(
                active,
                provider=planner.config.provider,
                model=planner.config.model,
            )
            + "\n"
        )
    out.flush()
    return True


def handle_grants_command(
    agent: Agent,
    arg_str: str,
    output: TextIO | None = None,
) -> bool:
    """List or clear active in-memory session permission grants."""
    out = output if output is not None else sys.stdout
    policy = agent.executor.policy
    if not isinstance(policy, PermissionEngine):
        out.write("[grants] Current policy does not support session grants.\n")
        out.flush()
        return False

    subcmd = arg_str.strip().lower()
    if subcmd == "clear":
        policy.clear_grants()
        out.write("[grants] Cleared all session grants.\n")
        out.flush()
        return True

    if subcmd == "revoke" or subcmd.startswith("revoke "):
        target = arg_str.strip()[len("revoke") :].strip()
        if not target:
            out.write("[grants] Usage: /grants revoke <host>[:port]\n")
            out.flush()
            return False
        removed = policy.revoke_domain(target)
        if removed:
            out.write(f"[grants] Revoked domain grant(s): {', '.join(removed)}.\n")
        else:
            out.write(f"[grants] No matching domain grant for '{target}'.\n")
        out.flush()
        return bool(removed)

    tool_grants = sorted(policy.grants.keys())
    domain_grants = sorted(policy.domain_grants)
    if not tool_grants and not domain_grants:
        out.write("[grants] No active session grants.\n")
    else:
        out.write(
            f"[grants] Active tool grants: {tool_grants}; domain grants: {domain_grants}\n"
        )
    out.flush()
    return True


def handle_config_command(
    loaded_config: LoadedConfig,
    output: TextIO | None = None,
) -> bool:
    """Display resolved configuration values and their winning sources."""
    out = output if output is not None else sys.stdout
    out.write(format_config_table(loaded_config) + "\n")
    out.flush()
    return True


def handle_doctor_command(agent: Agent, output: TextIO | None = None) -> bool:
    """Run read-only environment and failure diagnostics."""
    out = output if output is not None else sys.stdout
    config = getattr(agent, "config_snapshot", None)
    if config is None:
        class _Cfg:
            provider = getattr(getattr(agent, "provider", None), "name", "unknown")
            ollama_url = getattr(getattr(agent, "provider", None), "base_url", "")
            llama_attach = ""

        config = _Cfg()
    report, text = run_doctor(agent.workspace_root, config, quick=True)
    out.write(text + "\n")
    out.flush()
    return report.ok


def handle_rules_command(
    rules_loader: RulesLoader,
    touched_paths: list[str] | tuple[str, ...] = (),
    output: TextIO | None = None,
    arg: str = "",
) -> bool:
    """Display or manage per-workspace rules."""
    from butter.rules.loader import (
        delete_workspace_rule,
        get_workspace_rule,
        list_workspace_rules,
        toggle_workspace_rule,
        write_workspace_rule,
    )

    out = output if output is not None else sys.stdout
    raw = arg.strip()
    ws = rules_loader.workspace_root
    if not raw or raw in ("list", "show"):
        if raw == "list" and ws is not None:
            rows = list_workspace_rules(ws)
            if not rows:
                out.write("[rules] No workspace rules in .butter/rules/.\n")
            else:
                for item in rows:
                    state = "on" if item.get("enabled", True) else "off"
                    out.write(
                        f"  - {item['name']} [{state}] prio={item.get('priority', 50)} "
                        f"({item.get('tokens', 0)} tok)\n"
                    )
            out.flush()
            return True
        _, report = rules_loader.render(touched_paths=touched_paths)
        out.write(format_rules_report(report) + "\n")
        out.flush()
        return True

    if ws is None:
        out.write("[rules] No workspace root configured.\n")
        out.flush()
        return True

    parts = raw.split(None, 2)
    sub = parts[0].lower()
    target = parts[1] if len(parts) > 1 else ""
    rest = parts[2] if len(parts) > 2 else ""

    try:
        if sub in ("on", "off") and target:
            updated = toggle_workspace_rule(ws, target, sub == "on")
            out.write(f"[rules] '{updated['name']}' is now {sub}.\n")
        elif sub == "rm" and target:
            ok = delete_workspace_rule(ws, target)
            out.write(
                f"[rules] Deleted '{target}'.\n"
                if ok
                else f"[rules] Rule '{target}' not found.\n"
            )
        elif sub == "add" and target:
            if not rest:
                out.write("[rules] Usage: /rules add <name> <rule text>\n")
            else:
                created = write_workspace_rule(ws, target, rest, overwrite=False)
                out.write(f"[rules] Created '{created['name']}' ({created['tokens']} tok).\n")
        elif sub == "edit" and target:
            if not rest:
                cur = get_workspace_rule(ws, target)
                out.write(f"[rules] {cur['name']}:\n{cur.get('text', '')}\n")
            else:
                saved = write_workspace_rule(ws, target, rest, overwrite=True)
                out.write(f"[rules] Updated '{saved['name']}' ({saved['tokens']} tok).\n")
        else:
            out.write(
                "[rules] Usage: /rules [list|show|add <name> <text>|edit <name> <text>|"
                "on <name>|off <name>|rm <name>]\n"
            )
    except Exception as exc:
        out.write(f"[rules] Error: {exc}\n")
    out.flush()
    return True


def handle_editor_command(
    rules_loader: RulesLoader,
    workspace_root: Path,
    output: TextIO | None = None,
) -> bool:
    """Reload `.butter/editor-context.json` and replace the editor rules-zone rule."""
    out = output if output is not None else sys.stdout
    summary, warning = apply_editor_context(rules_loader, workspace_root)
    if warning:
        out.write(f"[editor] {warning}\n")
    context, _ = read_editor_context(workspace_root)
    if summary:
        tabs = len(context.open_tabs) if context is not None else 0
        diags = len(context.diagnostics) if context is not None else 0
        active = context.active_file if context is not None else ""
        out.write(
            f"[editor] Loaded context: active={active or '(none)'}, "
            f"{tabs} tab(s), {diags} diagnostic(s), {len(summary)} chars.\n"
        )
        out.write(summary + "\n")
    elif not warning:
        out.write(
            f"[editor] No {EDITOR_CONTEXT_RELATIVE.as_posix()} found; "
            f"editor context is off for this session.\n"
        )
    out.flush()
    return True


def handle_context_command(
    agent: Agent,
    window_tokens: int = 8192,
    output: TextIO | None = None,
) -> bool:
    """Display live token budget breakdown for system prompt, rules, tools, and history."""
    out = output if output is not None else sys.stdout
    report = compute_context_budget(agent, window_tokens=window_tokens)
    out.write(format_context_table(report) + "\n")
    out.flush()
    return True


def handle_usage_command(
    agent: Agent,
    arg: str = "",
    output: TextIO | None = None,
) -> bool:
    """Show today's token and cost totals, or the rolling 7-day / by-stage view."""
    out = output if output is not None else sys.stdout
    ledger: UsageLedger = getattr(agent, "usage_ledger", None) or UsageLedger()
    tokens = arg.split()
    week = "--week" in tokens
    by_stage = "--by-stage" in tokens
    variance = "--variance" in tokens
    web_only = "--web" in tokens
    if web_only:
        from butter.usage.stages import format_web_usage_report

        week_events = ledger.query_events(days=7)
        out.write(format_web_usage_report(week_events) + "\n")
    elif by_stage:
        from butter.usage.stages import (
            aggregate_by_stage,
            aggregate_by_template_version,
            format_stage_usage_report,
        )

        today_events = ledger.query_events(days=1)
        week_events = ledger.query_events(days=7)
        out.write(
            format_stage_usage_report(
                aggregate_by_stage(today_events),
                aggregate_by_stage(week_events),
                aggregate_by_template_version(week_events),
            )
            + "\n"
        )
    elif variance:
        from butter.usage.stages import (
            compute_task_variance,
            format_variance_report,
        )

        week_events = ledger.query_events(days=7)
        out.write(format_variance_report(compute_task_variance(week_events)) + "\n")
    elif week:
        report = ledger.report(days=7)
        out.write(
            format_usage_report(report, title="Usage — rolling 7 days") + "\n"
        )
    else:
        today = ledger.report(days=1)
        out.write(format_usage_report(today, title="Usage — today") + "\n")
        weekly = ledger.report(days=7)
        out.write(
            "Last 7 days: "
            f"{weekly.calls} calls · {weekly.tokens:,} tok · "
            f"${weekly.cost_usd:.4f}\n"
        )
    out.write(format_budget_status(ledger.budget()) + "\n")
    out.flush()
    return True


def usage_footer_suffix(agent: Agent) -> tuple[str, str]:
    """Return the short usage footer text and its level (ok/warn/cap)."""
    footer: UsageFooter | None = None
    footer_fn = getattr(agent, "usage_footer", None)
    if callable(footer_fn):
        footer = footer_fn()
    if footer is None:
        return "", "ok"
    return footer.text, footer.level


def handle_preset_command(
    agent: Agent,
    arg_str: str,
    output: TextIO | None = None,
) -> bool:
    """Display or switch the active model preset and show the prompt-size delta."""
    out = output if output is not None else sys.stdout
    target = arg_str.strip().lower()
    if not target:
        cur_budget = compute_context_budget(
            agent, window_tokens=agent.config.context_window_tokens
        )
        sys_tok = next(z.used_tokens for z in cur_budget.zones if z.name == "System prompt")
        tool_tok = next(z.used_tokens for z in cur_budget.zones if z.name == "Tool definitions")
        out.write(
            f"[preset] Active: {agent.config.preset_name} "
            f"(num_ctx={agent.config.context_window_tokens}, "
            f"short_descriptions={agent.config.short_descriptions}, "
            f"prompt={sys_tok} tok, tools={tool_tok} tok)\n"
            f"[preset] Available: {', '.join(sorted(PRESETS))} "
            f"(aliases: {', '.join(sorted(PRESET_ALIASES))})\n"
        )
        out.flush()
        return True

    canonical = PRESET_ALIASES.get(target, target)
    if canonical not in PRESETS:
        out.write(
            f"[preset] Unknown preset '{arg_str.strip()}'. "
            f"Available: {', '.join(sorted(PRESETS))} "
            f"(aliases: {', '.join(sorted(PRESET_ALIASES))}).\n"
        )
        out.flush()
        return False

    before = compute_context_budget(agent, window_tokens=agent.config.context_window_tokens)
    before_sys = next(z.used_tokens for z in before.zones if z.name == "System prompt")
    before_tools = next(z.used_tokens for z in before.zones if z.name == "Tool definitions")

    preset = PRESETS[canonical]
    agent.config.preset_name = preset.name
    agent.config.context_window_tokens = preset.num_ctx
    agent.config.short_descriptions = preset.short_descriptions
    if hasattr(agent.provider, "num_ctx"):
        agent.provider.num_ctx = preset.num_ctx
    if hasattr(agent.provider, "temperature"):
        agent.provider.temperature = preset.temperature
    if hasattr(agent.provider, "short_descriptions"):
        agent.provider.short_descriptions = preset.short_descriptions
    if preset.name == "default-cloud" and getattr(agent.provider, "name", "") == "ollama":
        out.write(
            "[preset] WARNING: cloud preset sets num_ctx=32000 on local Ollama; "
            "a large context uses more memory and can be slow. "
            "Use a smaller preset or a cloud provider.\n"
        )
    if agent.messages and agent.messages[0].role == "system":
        agent.messages[0] = Message(role="system", content=agent.build_system_prompt())

    after = compute_context_budget(agent, window_tokens=agent.config.context_window_tokens)
    after_sys = next(z.used_tokens for z in after.zones if z.name == "System prompt")
    after_tools = next(z.used_tokens for z in after.zones if z.name == "Tool definitions")
    out.write(
        f"[preset] Switched to '{preset.name}' (num_ctx={preset.num_ctx}, "
        f"short_descriptions={preset.short_descriptions}): "
        f"prompt {before_sys} -> {after_sys} tok, "
        f"tools {before_tools} -> {after_tools} tok.\n"
    )
    out.flush()
    return True


SUPPORTED_PROVIDERS: tuple[str, ...] = (
    "ollama",
    "llama",
    "gemini",
    "openai",
    "custom",
    "lmstudio",
    "vllm",
)


def store_provider_key(
    provider_name: str,
    api_key: str,
    global_config_dir: Path | None = None,
) -> Path:
    """Write a provider API key into ~/.butter/config.toml (least-secure store)."""
    config_dir = (
        global_config_dir if global_config_dir is not None else (Path.home() / ".butter")
    )
    config_dir.mkdir(parents=True, exist_ok=True)
    toml_path = config_dir / "config.toml"
    data: dict[str, Any] = {}
    if toml_path.is_file():
        with toml_path.open("rb") as f:
            loaded = tomllib.load(f)
        if isinstance(loaded, dict):
            data = loaded
    providers = data.get("providers")
    if not isinstance(providers, dict):
        providers = {}
        data["providers"] = providers
    pname = provider_name.strip().lower()
    section = providers.get(pname)
    if not isinstance(section, dict):
        section = {}
        providers[pname] = section
    section["api_key"] = api_key
    tomli_w: Any = importlib.import_module("tomli_w")
    with toml_path.open("wb") as f:
        tomli_w.dump(data, f)
    if os.name != "nt":
        try:
            os.chmod(toml_path, 0o600)
        except OSError:
            pass
    return toml_path


def _sync_loaded_config(
    loaded_config: LoadedConfig | None,
    agent: Agent,
    provider_source: str | None = None,
    model_source: str | None = None,
    num_ctx_source: str | None = None,
) -> None:
    """Keep /config values in sync with the active agent after switches."""
    if loaded_config is None:
        return
    cfg = loaded_config.config
    provider_value = getattr(agent.provider, "name", cfg.provider)
    cfg.provider = str(provider_value)
    if provider_source:
        loaded_config.sources["provider"] = provider_source
    model_value = getattr(agent.provider, "model", None)
    if isinstance(model_value, str) and model_value:
        cfg.model = model_value
    if model_source:
        loaded_config.sources["model"] = model_source
    cfg.num_ctx = agent.config.context_window_tokens
    if num_ctx_source:
        loaded_config.sources["num_ctx"] = num_ctx_source


def _prompt_provider_key(
    provider_name: str,
    input_fn: Callable[[str], str],
    key_input_fn: Callable[[str], str],
    output: TextIO,
) -> str | None:
    """Ask for a missing key without echoing it, and offer to store it."""
    env_var = key_env_var(provider_name)
    try:
        entered = key_input_fn(f"{env_var} for provider '{provider_name}': ").strip()
    except (KeyboardInterrupt, EOFError):
        return None
    if not entered:
        output.write(f"[provider] No key entered for '{provider_name}'.\n")
        output.flush()
        return None
    try:
        store_answer = input_fn(
            "Store this key in plaintext in ~/.butter/config.toml? "
            "Keyring is not used. [y/N]: "
        ).strip().lower()
    except (KeyboardInterrupt, EOFError):
        store_answer = "n"
    if store_answer in ("y", "yes"):
        try:
            path = store_provider_key(provider_name, entered)
            output.write(f"[provider] Stored key for '{provider_name}' in {path}.\n")
        except (OSError, ValueError, ImportError) as exc:
            output.write(f"[provider] Could not store key: {exc}\n")
    output.flush()
    return entered


def _switch_provider(
    agent: Agent,
    provider_name: str,
    model: str,
    base_url: str | None,
    output: TextIO,
    input_fn: Callable[[str], str],
    key_input_fn: Callable[[str], str],
    loaded_config: LoadedConfig | None,
    source_command: str,
) -> bool:
    """Rebuild the provider, preset, and system prompt while keeping history and grants."""
    pname = provider_name.strip().lower()
    current_provider = str(getattr(agent.provider, "name", "")).lower()
    current_key = getattr(agent.provider, "api_key", None)
    api_key_override: str | None = None
    if pname == current_provider and isinstance(current_key, str) and current_key:
        if current_key != "ollama":
            api_key_override = current_key
    audit_logger = agent.executor.audit_logger
    try:
        if (
            is_openai_compat_provider(pname)
            and requires_api_key(pname)
            and api_key_override is None
        ):
            resolved = resolve_api_key(pname)
            if not resolved.api_key:
                api_key_override = _prompt_provider_key(
                    pname, input_fn, key_input_fn, output
                )
                if api_key_override is None:
                    output.write(
                        f"[provider] Switch cancelled: no API key for '{pname}'.\n"
                    )
                    output.flush()
                    return False
        new_provider = build_provider(
            pname,
            model,
            base_url=base_url,
            audit_logger=audit_logger,
            api_key_override=api_key_override,
        )
    except ProviderError as exc:
        extra = (api_key_override,) if api_key_override else ()
        output.write(f"[provider] Error: {mask_secrets(str(exc), extra)}\n")
        output.flush()
        return False
    preset = lookup_preset(model, pname)
    history_count = len(agent.messages)
    agent.provider = new_provider
    agent.config.preset_name = preset.name
    agent.config.context_window_tokens = preset.num_ctx
    agent.config.short_descriptions = preset.short_descriptions
    if agent.messages and agent.messages[0].role == "system":
        agent.messages[0] = Message(role="system", content=agent.build_system_prompt())
    grants = getattr(agent.executor.policy, "grants", None)
    grant_count = len(grants) if isinstance(grants, dict) else 0
    provider_source = (
        f"switch ({source_command})" if pname != current_provider else None
    )
    _sync_loaded_config(
        loaded_config,
        agent,
        provider_source=provider_source,
        model_source=f"switch ({source_command})",
        num_ctx_source=f"preset ({preset.name})",
    )
    output.write(
        f"[provider] Switched to '{pname}' (model={model}, preset={preset.name}, "
        f"num_ctx={preset.num_ctx}); history: {history_count} messages, "
        f"grants: {grant_count}.\n"
    )
    output.flush()
    return True


def handle_provider_command(
    agent: Agent,
    arg_str: str,
    output: TextIO | None = None,
    input_fn: Callable[[str], str] | None = None,
    key_input_fn: Callable[[str], str] | None = None,
    loaded_config: LoadedConfig | None = None,
) -> bool:
    """Display or switch the active provider mid-session."""
    out = output if output is not None else sys.stdout
    read_input = input_fn if input_fn is not None else input
    read_key = key_input_fn if key_input_fn is not None else getpass.getpass
    parts = arg_str.strip().split()
    current_name = str(getattr(agent.provider, "name", "ollama")).lower()
    current_model = str(getattr(agent.provider, "model", ""))
    if not parts:
        out.write(
            f"[provider] Active: {current_name} (model={current_model})\n"
            f"[provider] Available: {', '.join(SUPPORTED_PROVIDERS)}\n"
        )
        out.flush()
        return True
    pname = parts[0].lower()
    if pname not in SUPPORTED_PROVIDERS:
        out.write(
            f"[provider] Unknown provider '{parts[0]}'. "
            f"Available: {', '.join(SUPPORTED_PROVIDERS)}.\n"
        )
        out.flush()
        return False
    if len(parts) >= 2:
        target_model = parts[1]
    elif pname != current_name:
        target_model = default_model(pname) or (
            DEFAULT_MODEL if pname == "ollama" else current_model
        )
    else:
        target_model = current_model
    base_url: str | None = None
    if pname == current_name:
        current_base = getattr(agent.provider, "base_url", None)
        default_base = default_base_url(pname)
        if isinstance(current_base, str) and current_base:
            if default_base and current_base == default_base.rstrip("/"):
                base_url = None
            else:
                base_url = current_base
    return _switch_provider(
        agent,
        pname,
        target_model,
        base_url,
        out,
        read_input,
        read_key,
        loaded_config,
        "/provider",
    )


def handle_model_command(
    agent: Agent,
    arg_str: str,
    output: TextIO | None = None,
    input_fn: Callable[[str], str] | None = None,
    key_input_fn: Callable[[str], str] | None = None,
    loaded_config: LoadedConfig | None = None,
) -> bool:
    """Switch the active model for the current provider mid-session."""
    out = output if output is not None else sys.stdout
    model = arg_str.strip()
    if not model:
        out.write("[model] Usage: /model <name>\n")
        out.flush()
        return False
    read_input = input_fn if input_fn is not None else input
    read_key = key_input_fn if key_input_fn is not None else getpass.getpass
    pname = str(getattr(agent.provider, "name", "ollama")).lower()
    base_url: str | None = None
    current_base = getattr(agent.provider, "base_url", None)
    if isinstance(current_base, str) and current_base:
        default_base = default_base_url(pname)
        if default_base and current_base == default_base.rstrip("/"):
            base_url = None
        else:
            base_url = current_base
    return _switch_provider(
        agent,
        pname,
        model,
        base_url,
        out,
        read_input,
        read_key,
        loaded_config,
        "/model",
    )


class SessionSelectionError(Exception):
    """Raised when a session cannot be selected or loaded for resume."""


def format_session_time(value: str) -> str:
    """Show an ISO timestamp as local 'YYYY-MM-DD HH:MM'."""
    if not value:
        return "unknown"
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return value
    if parsed.tzinfo is not None:
        parsed = parsed.astimezone()
    return parsed.strftime("%Y-%m-%d %H:%M")


def resolve_resume_id(store: SessionStore, value: str) -> str:
    """Resolve a `--resume` argument (empty, id, or unique prefix) to one id."""
    text = (value or "").strip()
    if not text:
        recent = store.get_most_recent_session_id()
        if not recent:
            raise SessionSelectionError(
                "No saved sessions for this workspace. Run butter without --resume to start one."
            )
        return recent
    matches = store.find_session_ids(text)
    if not matches:
        raise SessionSelectionError(
            f"No session id starts with '{text}' in {store.sessions_dir.as_posix()}."
        )
    if len(matches) > 1:
        rows = "\n".join(f"  {sid}" for sid in matches[:10])
        raise SessionSelectionError(
            f"Ambiguous session prefix '{text}' matches {len(matches)} sessions:\n{rows}\n"
            "Use a longer prefix or the full id."
        )
    return matches[0]


def load_session_for_resume(
    store: SessionStore, session_id: str, workspace: Path
) -> SessionLoadResult:
    """Load a session and refuse one recorded for a different workspace."""
    try:
        result = store.load_session(session_id)
    except SessionCorruptionError as err:
        raise SessionSelectionError(f"Could not load session {session_id}: {err}") from err
    recorded = result.header.workspace if result.header is not None else ""
    if recorded and not same_workspace(recorded, workspace):
        raise SessionSelectionError(
            f"Session {session_id} belongs to workspace {recorded}, not {workspace.as_posix()}."
        )
    return result


def latest_session_for_workspace(store: SessionStore, workspace: Path) -> str | None:
    """Return the newest session id whose header workspace matches this workspace."""
    for sess in store.list_sessions():
        if sess.message_count == 0 and sess.readable:
            continue
        recorded = store.session_workspace(sess.id)
        if not recorded or same_workspace(recorded, workspace):
            return sess.id
    return None


def format_sessions_list(
    summaries: list[SessionSummary],
    current_id: str | None,
    workspace: Path,
) -> str:
    """Format the `/sessions` table rows."""
    lines = [
        f"[sessions] {len(summaries)} session(s) for {workspace.as_posix()} "
        "(newest first, up to 20)."
    ]
    if not summaries:
        lines.append("  (no sessions yet)")
        return "\n".join(lines)
    for summary in summaries:
        mark = "*" if summary.id == current_id else " "
        started = format_session_time(summary.started_at)
        last = format_session_time(summary.last_activity)
        lines.append(
            f"  {mark} {summary.short_id}  started {started}  last {last}  "
            f"{summary.message_count:>3} msg  {summary.title}"
        )
    return "\n".join(lines)


class LiveSession:
    """Keeps the live conversation and its JSONL session file in sync."""

    def __init__(
        self,
        store: SessionStore,
        session_id: str,
        provider: str,
        model: str,
        messages: list[Message] | None = None,
        legacy: bool = False,
    ) -> None:
        self.store = store
        self.session_id = session_id
        self.file_messages: list[Message] = list(messages or [])
        self.writer = store.open_writer(
            session_id,
            provider=provider,
            model=model,
            written=list(self.file_messages),
            create_file=bool(self.file_messages),
        )
        if legacy:
            self.writer.rewrite(self.file_messages)
            store.retire_legacy_file(session_id)

    def persist(self, message: Message) -> None:
        """Append one event to the session file as it happens."""
        self.writer.append_message(message)
        self.file_messages.append(message)

    def ensure(self) -> None:
        """Append any message that missed the callback, or rewrite."""
        self.writer.ensure(self.file_messages)

    def rewrite(self, messages: list[Message]) -> None:
        """Replace the file atomically (after compaction) and track the new history."""
        self.writer.rewrite(messages)
        self.file_messages = list(messages)


def resume_banner_lines(
    result: SessionLoadResult,
    *,
    current_id: str,
    mode: str,
    provider: str,
    model: str,
) -> list[str]:
    """Build the resume banner lines shown after `[session] Resumed ...`."""
    header = result.header
    started = format_session_time(header.started_at if header is not None else "")
    last = "unknown"
    if result.path.exists():
        mtime = datetime.fromtimestamp(result.path.stat().st_mtime, timezone.utc)
        last = format_session_time(mtime.isoformat())
    repaired = sum(1 for msg in result.messages if msg.meta.get("synthetic"))
    lines = [
        f"[session] Started {started}, last activity {last}.",
        f"[session] Mode: {mode}. Domain grants: none.",
        "[session] Note: files in the workspace may have changed since this session started.",
    ]
    if repaired:
        lines.append(
            f"[session] Note: repaired {repaired} interrupted tool call(s) with a synthetic result."
        )
    header_provider = header.provider if header is not None else ""
    header_model = header.model if header is not None else ""
    if (header_provider and header_provider != provider) or (
        header_model and header_model != model
    ):
        lines.append(
            "[session] Note: the session header used "
            f"{header_provider or 'unknown'}/{header_model or 'unknown'}; "
            f"this run uses {provider}/{model}."
        )
    return lines


def _should_use_tui(plain: bool = False) -> bool:
    """Return True when interactive Rich TUI rendering should be used."""
    if plain or os.environ.get("NO_COLOR") or os.environ.get("BUTTER_PLAIN"):
        return False
    return bool(getattr(sys.stdout, "isatty", lambda: False)())


def _agent_status_footer(agent: Agent) -> str:
    """Compute the live status footer string for the active agent state."""
    model_now = getattr(agent.provider, "model", None) or agent.provider.name
    mode_now = str(getattr(agent.executor.policy, "mode", "ask"))
    tokens_now = agent.token_estimator.estimate_messages(
        agent.messages, tools=agent._visible_tools(), model=model_now
    )
    footer = format_status_footer(
        tokens_used=tokens_now,
        window_tokens=agent.config.context_window_tokens,
        mode=mode_now,
        provider_name=agent.provider.name,
        model_name=model_now,
    )
    mem_warning = footer_warning(
        agent.memory_fact_count(), agent.config.memory_soft_cap
    )
    if mem_warning:
        footer += f" | {mem_warning}"
    inj = getattr(agent, "_last_memory_injection", None)
    if inj is not None and getattr(inj, "injected_count", 0) > 0:
        n = inj.injected_count
        footer += f" | {n} recalled fact{'s' if n != 1 else ''} · {inj.tokens} tok"
    usage_text, _level = usage_footer_suffix(agent)
    if usage_text:
        footer += f" | {usage_text}"
    return footer


def run_interactive_chat(
    agent: Agent,
    session_store: SessionStore | None = None,
    new_session: bool = False,
    backup_store: BackupStore | None = None,
    input_fn: Callable[[str], str] | None = None,
    loaded_config: LoadedConfig | None = None,
    rules_loader: RulesLoader | None = None,
    verbose: bool = False,
    key_input_fn: Callable[[str], str] | None = None,
    resume: str | None = None,
    plain: bool = False,
    editor_context: str = "",
    planner: PlannerRuntime | None = None,
) -> int:
    """Run interactive chat session reading from stdin with session persistence."""
    prev_butter_plain = os.environ.get("BUTTER_PLAIN")
    if plain:
        os.environ["BUTTER_PLAIN"] = "1"
    try:
        return _run_interactive_chat_impl(
            agent=agent,
            session_store=session_store,
            new_session=new_session,
            backup_store=backup_store,
            input_fn=input_fn,
            loaded_config=loaded_config,
            rules_loader=rules_loader,
            verbose=verbose,
            key_input_fn=key_input_fn,
            resume=resume,
            plain=plain,
            editor_context=editor_context,
            planner=planner,
        )
    finally:
        mgr = getattr(agent, "mcp_manager", None)
        if mgr is not None:
            mgr.close()
        if plain:
            if prev_butter_plain is None:
                os.environ.pop("BUTTER_PLAIN", None)
            else:
                os.environ["BUTTER_PLAIN"] = prev_butter_plain


def _run_interactive_chat_impl(
    agent: Agent,
    session_store: SessionStore | None = None,
    new_session: bool = False,
    backup_store: BackupStore | None = None,
    input_fn: Callable[[str], str] | None = None,
    loaded_config: LoadedConfig | None = None,
    rules_loader: RulesLoader | None = None,
    verbose: bool = False,
    key_input_fn: Callable[[str], str] | None = None,
    resume: str | None = None,
    plain: bool = False,
    editor_context: str = "",
    planner: PlannerRuntime | None = None,
) -> int:
    """Inner implementation of run_interactive_chat."""
    store = session_store or SessionStore(workspace=agent.workspace_root)
    active_backup_store = backup_store or BackupStore(workspace_root=agent.workspace_root)
    read_input: Callable[[str], str]
    if input_fn is not None:
        read_input = input_fn
    elif _should_use_tui(plain=plain):
        read_input = PromptInput(
            history_path=agent.workspace_root / ".butter" / "history",
            bottom_toolbar=lambda: _agent_status_footer(agent),
        )
    else:
        read_input = input
    model_name = getattr(agent.provider, "model", None) or (
        loaded_config.config.model if loaded_config is not None else agent.provider.name
    )
    provider_name = getattr(agent.provider, "name", "unknown")

    session_id: str
    session_status: str
    session_notices: list[str] = []
    resumed: SessionLoadResult | None = None
    load_failed = False
    agent._session_id = ""  # set to the active session id below

    if resume is not None:
        try:
            session_id = resolve_resume_id(store, resume)
            resumed = load_session_for_resume(store, session_id, agent.workspace_root)
        except SessionSelectionError as err:
            print(f"Error: {err}", file=sys.stderr)
            return 2
    elif not new_session:
        recent_id = latest_session_for_workspace(store, agent.workspace_root)
        if recent_id:
            try:
                resumed = store.load_session(recent_id)
                session_id = recent_id
            except SessionCorruptionError as err:
                session_id = store.create_session_id()
                agent.messages = []
                load_failed = True
                session_status = (
                    f"Warning: could not load previous session ({err}). "
                    f"Started new session {session_id}."
                )
        if resumed is None and not load_failed:
            session_id = store.create_session_id()
            agent.messages = []
            session_status = f"Started new session {session_id}."
    else:
        session_id = store.create_session_id()
        agent.messages = []
        session_status = f"Started new session {session_id}."

    agent._session_id = session_id
    live: LiveSession
    compacted_notice = ""
    if resumed is not None:
        live = LiveSession(
            store,
            session_id,
            provider=str(provider_name),
            model=str(model_name),
            messages=resumed.messages,
            legacy=resumed.legacy,
        )
        file_count = len(resumed.messages)
        agent.messages = list(resumed.messages)
        session_notices = list(resumed.notices)
        session_status = f"Resumed session {session_id} ({file_count} messages)."
        compaction = compact_messages(
            agent, window_tokens=agent.config.context_window_tokens, force=False
        )
        if compaction.compacted:
            compacted_notice = f"{compaction.notice} ({compaction.method})"
            live.rewrite(agent.messages)
        if estimate_history_chars(agent.messages) > store.max_context_chars:
            truncated_messages, was_truncated = store.truncate_history(agent.messages)
            if was_truncated:
                agent.messages = truncated_messages
                session_status += " (earlier history trimmed to context budget)"
    else:
        live = LiveSession(
            store, session_id, provider=str(provider_name), model=str(model_name)
        )
    agent.on_message = live.persist
    store.prune_old_sessions(protected={session_id})
    active_rules = (
        rules_loader or agent.rules_loader or RulesLoader(workspace_root=agent.workspace_root)
    )
    _, startup_rules_report = active_rules.render()
    if planner is None and loaded_config is not None:
        from butter.providers.presets import worker_tier_for_preset

        worker_preset = lookup_preset(str(model_name), str(provider_name))
        worker_style, worker_max_files = worker_tier_for_preset(worker_preset)
        planner = planner_runtime_from_config(
            agent.workspace_root,
            loaded_config.config,
            audit_logger=agent.audit_logger,
            usage_ledger=agent.usage_ledger,
            rules_loader=active_rules,
            memory_index=agent.memory_index,
            session_id=session_id,
            input_fn=read_input,
            output=sys.stdout,
            offline=loaded_config.config.offline,
            max_files_per_unit=worker_max_files,
            instruction_style=worker_style,
        )
    print(
        f"Butter v{__version__} | model: {model_name} | "
        f"rules: {len(startup_rules_report.included)} | "
        f"workspace: {agent.workspace_root.as_posix()}"
    )
    if planner is not None:
        print(planner.banner_text())
        startup_planner_notice = planner.take_notice()
        if startup_planner_notice:
            print(f"[planner] {startup_planner_notice}", file=sys.stderr)
    if startup_rules_report.compat_sources:
        compat_list = ", ".join(startup_rules_report.compat_sources)
        print(
            f"[rules] Loaded compatibility rules from {compat_list} "
            "(create .butter/rules/ to override)."
        )
    for warn in startup_rules_report.warnings:
        print(f"[rules] WARNING: {warn}")
    if loaded_config is not None and loaded_config.sources.get("num_ctx") == "default":
        loaded_config.config.num_ctx = agent.config.context_window_tokens
        loaded_config.sources["num_ctx"] = f"preset ({agent.config.preset_name})"
    if agent.config.offline:
        print("Offline mode: network tools disabled, local provider only.")
    elif agent.config.no_web:
        print("No-web mode: network tools disabled.")
    print(f"[session] {session_status}")
    if resumed is not None:
        policy = agent.executor.policy
        mode_now = policy.mode if isinstance(policy, PermissionEngine) else "custom"
        for line in resume_banner_lines(
            resumed,
            current_id=session_id,
            mode=mode_now,
            provider=str(provider_name),
            model=str(model_name),
        ):
            print(line)
    for notice in session_notices:
        print(f"[session] {notice}")
    if compacted_notice:
        print(f"[context] {compacted_notice}")
    print("Type a prompt to begin, or 'exit' / Ctrl+C to quit.\n")
    last_tool_title: str | None = None
    last_tool_output: str | None = None
    turn_running = False

    slash_registry = SlashCommandRegistry()

    def _cmd_help(_arg: str) -> None:
        print(slash_registry.format_help())

    def _cmd_tools(arg: str) -> None:
        trimmed = arg.strip()
        reg = agent.executor.registry
        policy_mode = getattr(agent.executor.policy, "mode", "ask")
        mode_str = policy_mode if isinstance(policy_mode, str) else "ask"
        offline_flag = agent.config.offline or agent.config.no_web
        active_mcp, excluded_mcp, mcp_slots = reg.mcp_budget_report(
            mode=mode_str, offline=offline_flag
        )
        all_mcp = reg.list_mcp_tools(mode=mode_str, offline=offline_flag)

        if trimmed.lower() == "select" or trimmed.lower().startswith("select "):
            if not all_mcp:
                print("No MCP tools available to select.")
                return
            sel_arg = trimmed[len("select") :].strip()
            if not sel_arg:
                print(f"MCP tools (max {mcp_slots} active slots; total tool budget 16):")
                active_names = {t.name for t in active_mcp}
                for idx, tool in enumerate(all_mcp, 1):
                    mark = "x" if tool.name in active_names else " "
                    print(f"  [{mark}] {idx}. {tool.name} [{tool.risk.value}]")
                sel_arg = read_input(
                    "Select MCP tool numbers (comma-separated, 'all', or 'none'): "
                ).strip()
            if not sel_arg:
                print("Selection unchanged.")
                return
            if sel_arg.lower() == "none":
                reg.set_mcp_selection(())
                save_mcp_selection(agent.workspace_root, ())
                print("Disabled all MCP tools for model exposure (0 active).")
                return
            if sel_arg.lower() == "all":
                chosen = [t.name for t in all_mcp[:mcp_slots]]
                reg.set_mcp_selection(chosen)
                save_mcp_selection(agent.workspace_root, chosen)
                print(f"Selected {len(chosen)}/{mcp_slots} MCP tool(s): {', '.join(chosen)}")
                return
            chosen_names: list[str] = []
            for part in sel_arg.split(","):
                token = part.strip()
                if not token:
                    continue
                if token.isdigit():
                    pos = int(token) - 1
                    if 0 <= pos < len(all_mcp):
                        t_name = all_mcp[pos].name
                        if t_name not in chosen_names:
                            chosen_names.append(t_name)
                elif any(t.name == token for t in all_mcp):
                    if token not in chosen_names:
                        chosen_names.append(token)
            if len(chosen_names) > mcp_slots:
                print(
                    f"[tools] Note: capped selection to {mcp_slots} MCP slots "
                    f"(dropped {len(chosen_names) - mcp_slots})."
                )
                chosen_names = chosen_names[:mcp_slots]
            reg.set_mcp_selection(chosen_names)
            save_mcp_selection(agent.workspace_root, chosen_names)
            shown = ", ".join(chosen_names) if chosen_names else "none"
            print(f"Selected {len(chosen_names)}/{mcp_slots} MCP tool(s): {shown}")
            return

        tools_now = agent._visible_tools()
        if not tools_now:
            print("No tools available in the current mode.")
            return
        print(f"Active tools ({len(tools_now)}):")
        for tool in tools_now:
            short = getattr(tool, "description_short", "") or tool.description.splitlines()[0]
            print(f"  {tool.name:<14} [{tool.risk.value:<7}] {short}")
        if all_mcp:
            print(
                f"MCP budget: {len(active_mcp)}/{mcp_slots} slots active "
                f"({len(excluded_mcp)} excluded). Use /tools select to choose."
            )
        else:
            print(
                "\nAttach an MCP server in .butter/config.toml:\n"
                "  [mcp_servers.my_server]\n"
                '  command = "npx"\n'
                '  args = ["-y", "@modelcontextprotocol/server-filesystem", "."]'
            )
        from butter.mcp.presets import list_mcp_servers_summary
        from butter.web.setup import managed_searxng_status

        servers = list_mcp_servers_summary(agent.workspace_root)
        sx = managed_searxng_status()
        print(
            f"Search: SearXNG={sx['status']} (docker={sx['docker_available']}) | fallback=ddgs"
        )
        print(
            "MCP servers: "
            + (
                ", ".join(f"{s['name']} ({s['command']})" for s in servers)
                if servers
                else "none configured"
            )
        )

    def _cmd_rules(arg: str) -> None:
        cleaned = arg.strip()
        if cleaned.lower().startswith("add "):
            rest = cleaned[4:].strip()
            if "|" in rest:
                rname, rtext = rest.split("|", 1)
            else:
                rname, rtext = "custom-rule", rest
            from butter.rules.loader import write_workspace_rule

            try:
                saved = write_workspace_rule(
                    agent.workspace_root, rname.strip(), rtext.strip()
                )
                print(
                    f"[rules] Saved workspace rule '{saved['name']}' "
                    f"({saved['tokens']} tok) in .butter/rules/."
                )
            except Exception as exc:
                print(f"[rules] Could not save rule: {exc}")
            return
        handle_rules_command(active_rules, arg=arg)
        if not cleaned:
            print("Tip: add a rule with `/rule <text>` or `/rules add <name> | <text>`.")

    def _cmd_skills(arg: str) -> None:
        from butter.skills.loader import (
            delete_workspace_skill,
            load_skills,
            save_workspace_skill,
            select_skills_for_prompt,
            set_skill_enabled,
        )

        cleaned = arg.strip()
        parts = cleaned.split(None, 1) if cleaned else []
        sub = parts[0].lower() if parts else "list"
        rest = parts[1].strip() if len(parts) > 1 else ""

        if sub == "add":
            segs = [s.strip() for s in rest.split("|", 2)]
            if len(segs) < 3 or not all(segs):
                print("[skills] Usage: /skills add <name> | <description> | <text>")
                return
            try:
                p = save_workspace_skill(
                    agent.workspace_root,
                    name=segs[0],
                    description=segs[1],
                    instructions=segs[2],
                )
                print(f"[skills] Saved '{segs[0]}' to {p}")
            except Exception as exc:
                print(f"[skills] Error: {exc}")
            return

        if sub in ("on", "off"):
            if not rest:
                print(f"[skills] Usage: /skills {sub} <name>")
                return
            try:
                set_skill_enabled(agent.workspace_root, rest, sub == "on")
                print(f"[skills] '{rest}' turned {sub}.")
            except Exception as exc:
                print(f"[skills] Error: {exc}")
            return

        if sub in ("remove", "rm", "delete"):
            if not rest:
                print("[skills] Usage: /skills remove <name>")
                return
            try:
                ok = delete_workspace_skill(agent.workspace_root, rest)
                print(
                    f"[skills] Removed '{rest}'."
                    if ok
                    else f"[skills] Workspace skill '{rest}' not found."
                )
            except Exception as exc:
                print(f"[skills] Error: {exc}")
            return

        skills = load_skills(agent.workspace_root)
        if not skills:
            print("[skills] No skills found in .butter/skills/ or ~/.butter/skills/.")
            return
        win = int(getattr(agent.config, "context_window_tokens", 8192) or 8192)
        meta, _ = select_skills_for_prompt(
            skills, " ".join(s.name for s in skills), window_tokens=win, max_skills=len(skills)
        )
        print(f"[skills] {len(skills)} skill(s) (window={win} tok):")
        meta_map = {m["name"]: m for m in meta}
        for sk in skills:
            state_tag = "on" if sk.enabled else "off"
            info = meta_map.get(sk.name)
            tier_str = (
                f"{info['tier']}, {info['tokens']} tok" if info else "disabled/over-budget"
            )
            print(
                f"  - [{state_tag}] [{sk.source}] {sk.name} ({tier_str}) "
                f"triggers={list(sk.triggers)}"
            )

    def _cmd_editor(_arg: str) -> None:
        handle_editor_command(active_rules, agent.workspace_root)

    def _cmd_rule(arg: str) -> None:
        if arg:
            added = active_rules.add_session_rule(arg)
            print(f"[rules] Added session rule '{added.name}' ({added.tokens} tok).")
        else:
            print("[rules] Usage: /rule <instruction text>")

    def _cmd_remember(arg: str) -> None:
        mem_store = agent.memory_store
        if not arg:
            _cmd_memory("")
            return
        wanted = normalize_fact(" ".join(arg.split()))
        already_exists = any(normalize_fact(f.text) == wanted for f in mem_store.list())
        try:
            saved = mem_store.add(arg, source="user")
        except MemoryError as err:
            print(f"[memory] {err}")
            return
        if already_exists:
            print(f"[memory] That fact is already saved (#{saved.id}): {saved.text}")
            return
        agent.memory_index.reindex()
        agent.invalidate_memory_count()
        facts_count = len(mem_store.list())
        logger = agent.executor.audit_logger
        if logger is not None:
            logger.log_event(
                "memory_add",
                {"id": saved.id, "length": len(saved.text), "facts": facts_count},
            )
        print(
            f"[memory] Saved fact #{saved.id} ({len(saved.text)} chars). "
            f"{facts_count} fact(s) in {mem_store.memory_dir.as_posix()}"
        )
        warn = soft_cap_warning(facts_count, agent.config.memory_soft_cap)
        if warn:
            print(f"[memory] {warn}")

    def _memory_tag(tokens: list[str]) -> None:
        from butter.memory.store import validate_tags

        mem_store = agent.memory_store
        if len(tokens) < 4 or tokens[2].lower() not in {"add", "remove"}:
            print("[memory] Usage: /memory tag <id> add|remove <tags...>")
            return
        try:
            fact_id = int(tokens[1])
        except ValueError:
            print("[memory] Usage: /memory tag <id> add|remove <tags...>")
            return
        fact = mem_store.get(fact_id)
        if fact is None:
            print(f"[memory] Fact {fact_id} not found.")
            return
        action = tokens[2].lower()
        try:
            new_tags = validate_tags([" ".join(t.split()) for t in tokens[3:] if t.strip()])
        except MemoryError as err:
            print(f"[memory] {err}")
            return
        if action == "add":
            combined = union_tags(fact.tags, new_tags)
        else:
            drop = {t.lower() for t in new_tags}
            combined = tuple(t for t in fact.tags if t.lower() not in drop)
        try:
            updated = mem_store.set_tags(fact_id, combined)
        except MemoryError as err:
            print(f"[memory] {err}")
            return
        agent.memory_index.reindex()
        print(f"[memory] Tags for fact #{fact_id}: [{', '.join(updated.tags)}]")

    def _memory_prune() -> None:
        mem_store = agent.memory_store
        facts = mem_store.list()
        items = find_prune_items(facts)
        if not items:
            print("[memory] Nothing to prune: no stale or near-duplicate facts.")
            return
        by_id = {fact.id: fact for fact in facts}
        print(
            f"[memory] {len(items)} prune candidate(s). "
            "Nothing changes until you confirm."
        )
        for item in items:
            if item.kind == "stale":
                fact = by_id.get(item.ids[0])
                if fact is None:
                    continue
                print(f"  stale #{fact.id} ({item.reason}): {fact.text}")
                answer = read_input("  keep or forget? [keep]: ").strip().lower() or "keep"
                if answer in {"forget", "f"}:
                    _cmd_forget(str(fact.id), note=False)
                else:
                    print(f"  kept #{fact.id}.")
            else:
                first = by_id.get(item.ids[0])
                second = by_id.get(item.ids[1])
                if first is None or second is None:
                    continue
                print(f"  duplicate #{first.id} and #{second.id} ({item.reason}):")
                print(f"    #{first.id}: {first.text}")
                print(f"    #{second.id}: {second.text}")
                answer = (
                    read_input(
                        "  keep, forget <id>, forget both, or merge? [keep]: "
                    ).strip().lower()
                    or "keep"
                )
                parts = answer.split()
                choice = parts[0] if parts else "keep"
                target_ids: list[int] = []
                if choice in {"forget", "f"}:
                    arg = parts[1].lstrip("#") if len(parts) >= 2 else ""
                    if arg == "both":
                        target_ids = [first.id, second.id]
                    elif arg in {str(first.id), str(second.id)}:
                        target_ids = [int(arg)]
                    else:
                        print(
                            f"  Give an id to forget: forget #{first.id}, "
                            f"forget #{second.id}, or forget both."
                        )
                if target_ids:
                    for fact_id in target_ids:
                        _cmd_forget(str(fact_id), note=False)
                elif choice in {"merge", "m"}:
                    merged_tags = union_tags(first.tags, second.tags)
                    try:
                        edit_answer = read_input("  edit kept fact text? [y/N]: ").strip().lower()
                        if edit_answer in {"y", "yes", "e"}:
                            new_text = read_input("  new text: ")
                            mem_store.update(first.id, text=new_text, tags=merged_tags)
                        else:
                            mem_store.set_tags(first.id, merged_tags)
                    except MemoryError as err:
                        print(f"[memory] Merge failed: {err}")
                        continue
                    agent.memory_index.reindex()
                    print(
                        f"[memory] Merged into #{first.id}; "
                        f"tags: [{', '.join(merged_tags)}]"
                    )
                    _cmd_forget(str(second.id), note=False)
                else:
                    print(f"  kept #{first.id} and #{second.id}.")

    def _cmd_memory(arg: str) -> None:
        mem_store = agent.memory_store
        tokens = arg.strip().split()
        sub = tokens[0].lower() if tokens else ""
        if sub == "prune":
            _memory_prune()
            return
        if sub == "tag":
            _memory_tag(tokens)
            return
        if sub == "show" and len(tokens) >= 2:
            try:
                fact_id = int(tokens[1])
            except ValueError:
                print("[memory] Usage: /memory show <id>")
                return
            fact = mem_store.get(fact_id)
            if fact is None:
                print(f"[memory] Fact {fact_id} not found.")
                return
            print(
                f"Fact #{fact.id} ({fact.source}, created {fact.created}, "
                f"updated {fact.updated}, hits={fact.hits}, tags={list(fact.tags)}):\n"
                f"  {fact.text}"
            )
            return
        if sub == "edit" and len(tokens) >= 2:
            try:
                fact_id = int(tokens[1])
            except ValueError:
                print("[memory] Usage: /memory edit <id>")
                return
            fact = mem_store.get(fact_id)
            if fact is None or fact.path is None:
                print(f"[memory] Fact {fact_id} not found.")
                return
            editor = os.environ.get("EDITOR", "").strip()
            if editor:
                import subprocess

                from butter.memory.store import parse_fact_file, validate_fact_text

                before_bytes = fact.path.read_bytes()
                subprocess.run([editor, str(fact.path)], check=False)
                edited = parse_fact_file(fact.path)
                try:
                    if edited is None:
                        raise MemoryError("Edited file has invalid front matter or empty body.")
                    if "\n" in edited.text or "\r" in edited.text:
                        raise MemoryError("Fact must be a single line.")
                    validate_fact_text(edited.text)
                except MemoryError as err:
                    fact.path.write_bytes(before_bytes)
                    print(f"[memory] Rejected edit (restored original): {err}")
                    return
                agent.memory_index.reindex()
                print(f"[memory] Reindexed after editing {fact.path.name}.")
            else:
                print(f"[memory] Fact file: {fact.path}")
            return
        if sub in {"show", "edit"}:
            print(f"[memory] Usage: /memory {sub} <id>")
            return

        facts = mem_store.list()
        if not facts:
            print(
                f"[memory] No facts yet. Usage: /remember <fact> "
                f"(dir: {mem_store.memory_dir})"
            )
            return
        total_bytes = sum(
            f.path.stat().st_size for f in facts if f.path is not None and f.path.exists()
        )
        all_tags = sorted({tag for f in facts for tag in f.tags})
        print(
            f"[memory] {len(facts)} fact(s), {total_bytes} bytes in "
            f"{mem_store.memory_dir.as_posix()}"
        )
        warning = soft_cap_warning(len(facts), agent.config.memory_soft_cap)
        if warning:
            print(f"[memory] {warning}")
        for fact in facts[-10:]:
            date_str = (fact.updated or fact.created)[:10] or "unknown"
            print(f"  {fact.id} | {date_str} | {fact.text}")
        if all_tags:
            print(f"  tags: {', '.join(all_tags)}")

    def _cmd_forget(arg: str, *, note: bool = True) -> None:
        raw = arg.strip()
        if not raw:
            print("[memory] Usage: /forget <id>")
            return
        try:
            fact_id = int(raw)
        except ValueError:
            print("[memory] Usage: /forget <id>")
            return
        existing = agent.memory_store.get(fact_id)
        if agent.memory_store.delete(fact_id):
            agent.memory_index.reindex()
            agent.invalidate_memory_count()
            audit = agent.executor.audit_logger
            if audit is not None:
                audit.log_event(
                    "memory_forget",
                    {
                        "id": fact_id,
                        "length": len(existing.text) if existing is not None else 0,
                    },
                )
            if note:
                print(
                    f"[memory] Forgot fact #{fact_id}. "
                    "Note: earlier turns may still contain it; use /new to start a fresh session."
                )
            else:
                print(f"[memory] Forgot fact #{fact_id}.")
        else:
            print(f"[memory] Fact #{fact_id} not found.")

    def _cmd_mode(arg: str) -> None:
        handle_mode_command(agent, arg, planner=planner)

    def _cmd_planner(arg: str) -> None:
        sub = arg.strip().lower()
        if planner is not None and sub in ("on", "off"):
            planner.mode = "always" if sub == "on" else "off"
            print(f"[planner] mode: {planner.mode}")
            return
        handle_planner_command(planner, arg)

    def _cmd_plan(arg: str) -> None:
        handle_plan_command(planner, arg)

    def _cmd_grants(arg: str) -> None:
        handle_grants_command(agent, arg)

    def _cmd_provider(arg: str) -> None:
        handle_provider_command(
            agent,
            arg,
            input_fn=read_input,
            key_input_fn=key_input_fn,
            loaded_config=loaded_config,
        )

    def _cmd_model(arg: str) -> None:
        trimmed = arg.strip()
        sub, _, rest = trimmed.partition(" ")
        if sub.lower() in (
            "list",
            "pull",
            "info",
            "rm",
            "scan",
            "suggest",
            "tune",
        ):
            cfg_now = (
                loaded_config.config
                if loaded_config is not None
                else load_config(workspace_root=agent.workspace_root).config
            )
            handle_model_cli(
                [sub.lower(), *rest.split()],
                cfg_now,
                agent.workspace_root,
                input_fn=read_input,
                hf_token=os.environ.get("HF_TOKEN", ""),
            )
            return
        handle_model_command(
            agent,
            arg,
            input_fn=read_input,
            key_input_fn=key_input_fn,
            loaded_config=loaded_config,
        )

    def _cmd_models(_arg: str) -> None:
        active_model = getattr(agent.provider, "model", None) or agent.provider.name
        print(f"Active model: {active_model} (provider: {agent.provider.name})")
        print("Configured presets:")
        for preset_key, preset_val in PRESETS.items():
            marker = "*" if preset_key == active_model else " "
            print(
                f" {marker} {preset_key:<20} num_ctx={preset_val.num_ctx} "
                f"tools={preset_val.tool_calling}"
            )

    def _cmd_mcp(arg: str) -> None:
        mgr = getattr(agent, "mcp_manager", None)
        trimmed = arg.strip()
        if trimmed.lower() == "restart" or trimmed.lower().startswith("restart "):
            target = trimmed[len("restart") :].strip()
            if mgr is None:
                print("No MCP servers configured.")
                return
            try:
                mgr.restart(target, agent.executor.registry)
            except KeyError as err:
                print(f"Error: {err}", file=sys.stderr)
                return
            print(mgr.format_status())
            return
        if mgr is not None:
            print(mgr.format_status())
        else:
            print("No MCP servers configured.")

    def _cmd_config(_arg: str) -> None:
        active_cfg = loaded_config or load_config(workspace_root=agent.workspace_root)
        handle_config_command(active_cfg)

    def _cmd_context(arg: str) -> None:
        cleaned = arg.strip()
        if cleaned:
            try:
                new_win = int(cleaned)
            except ValueError:
                print("[context] Usage: /ctx <tokens> (e.g. /ctx 16384)")
                return
            if new_win < 1024 or new_win > 2_000_000:
                print("[context] Window must be between 1024 and 2000000 tokens.")
                return
            agent.config.context_window_tokens = new_win
            if hasattr(agent.provider, "num_ctx"):
                agent.provider.num_ctx = new_win
            if loaded_config is not None:
                loaded_config.config.num_ctx = new_win
                loaded_config.sources["num_ctx"] = "user (/ctx)"
            cfg_path = Path.home() / ".butter" / "config.toml"
            try:
                import tomllib

                import tomli_w

                existing: dict[str, Any] = {}
                if cfg_path.is_file():
                    with cfg_path.open("rb") as fh:
                        loaded_toml = tomllib.load(fh)
                    if isinstance(loaded_toml, dict):
                        existing = loaded_toml
                models_tbl = dict(existing.get("models") or {})
                pname = getattr(agent.provider, "name", provider_name)
                mname = getattr(agent.provider, "model", model_name)
                mkey = f"{pname}:{mname}"
                entry = dict(models_tbl.get(mkey) or {})
                entry["context_window_tokens"] = new_win
                models_tbl[mkey] = entry
                existing["models"] = models_tbl
                cfg_path.parent.mkdir(parents=True, exist_ok=True)
                cfg_path.write_bytes(tomli_w.dumps(existing).encode("utf-8"))
            except Exception:
                pass
            print(f"[context] Updated context window to {new_win:,} tokens.")
            return
        handle_context_command(agent, window_tokens=agent.config.context_window_tokens)
        print("Tip: update window for this model with `/ctx <tokens>` (e.g. `/ctx 16384`).")

    def _cmd_preset(arg: str) -> None:
        handle_preset_command(agent, arg)
        if loaded_config is not None:
            loaded_config.config.num_ctx = agent.config.context_window_tokens
            loaded_config.sources["num_ctx"] = f"preset ({agent.config.preset_name})"

    def _cmd_compact(_arg: str) -> None:
        res_c = compact_messages(
            agent, window_tokens=agent.config.context_window_tokens, force=True
        )
        if res_c.compacted:
            print(f"[context] {res_c.notice} ({res_c.method})")
            live.rewrite(agent.messages)
        else:
            print("[context] Nothing to compact yet.")

    session_attachments: list[str] = []

    def _cmd_attach(arg: str) -> None:
        import shlex

        raw_arg = arg.strip()
        if not raw_arg:
            print("[attach] Usage: /attach <path>...")
            return
        try:
            paths = shlex.split(raw_arg, posix=(os.name != "nt"))
        except ValueError:
            paths = raw_arg.split()
        from butter.attachments.extractors import extract_attachment
        from butter.attachments.extras import (
            EXTRA_APPROX_MB,
            ExtraGroup,
            check_missing_extras,
            ensure_extra_installed,
            is_always_install_enabled,
            set_always_install_enabled,
        )
        from butter.attachments.store import AttachmentStore

        store = AttachmentStore(agent.workspace_root)
        audit = getattr(agent, "audit_logger", None)
        for p in paths:
            try:
                att = store.add_file(p, source="cli", audit_logger=audit)
                needed_group: ExtraGroup | None = (
                    "ocr"
                    if att.kind == "image"
                    else ("docs" if att.kind in ("pdf", "docx", "xlsx") else None)
                )
                if needed_group is not None:
                    miss = check_missing_extras().get(needed_group, [])
                    if miss and not is_always_install_enabled():
                        mb = EXTRA_APPROX_MB.get(needed_group, 50)
                        lbl = (
                            "read images (OCR)"
                            if needed_group == "ocr"
                            else f"read {att.kind.upper()} files"
                        )
                        ans = read_input(
                            f"To {lbl}, Butter needs: {', '.join(miss)} (about {mb} MB). "
                            "Install now? [y/N/a (always)]: "
                        ).strip().lower()
                        if ans in ("y", "yes", "a", "always"):
                            if ans in ("a", "always"):
                                set_always_install_enabled(True)
                            ok_inst, msg_inst = ensure_extra_installed(
                                needed_group,
                                offline=bool(agent.config.offline or agent.config.no_web),
                                on_progress=lambda m: print(f"[attach] {m}", flush=True),
                            )
                            if not ok_inst:
                                print(f"[attach] {msg_inst}")
                                continue
                        else:
                            print(f"[attach] {att.name}: needs {needed_group.upper()} support")
                            continue
                ready = extract_attachment(
                    store,
                    att.id,
                    on_progress=lambda d, t, st: print(
                        f"[attach] {att.name}: {st} ({d}/{t})", flush=True
                    ),
                )
                if ready.id not in session_attachments:
                    session_attachments.append(ready.id)
                print(
                    f"[attach] {ready.id} ({ready.kind}) {ready.name} — "
                    f"~{ready.tokens_estimate} tok [{ready.status}]"
                )
                if ready.kind == "image" and ready.status == "ready":
                    try:
                        txt_body = store.read_text(ready.id)
                    except FileNotFoundError:
                        txt_body = ""
                    if not txt_body.strip():
                        print(
                            "[attach] No text found (image only); a vision model is not "
                            "available, so the model will not see the picture itself."
                        )
                for w in ready.warnings:
                    print(f"[attach] warning: {w}")
            except KeyboardInterrupt:
                print("[attach] Cancelled.")
                return
            except Exception as exc:
                print(f"[attach] Error '{p}': {exc}")

    def _cmd_attachments(_arg: str) -> None:
        from butter.attachments.store import AttachmentStore

        items = AttachmentStore(agent.workspace_root).list_attachments()
        if not items:
            print("[attachments] None stored in this workspace.")
            return
        for a in items:
            active_tag = " [queued]" if a.id in session_attachments else ""
            print(
                f"  - {a.id}  {a.kind:<5}  {a.name}  ~{a.tokens_estimate} tok  "
                f"({a.status}){active_tag}"
            )

    def _cmd_detach(arg: str) -> None:
        target = arg.strip().lower()
        if not target:
            print("[detach] Usage: /detach <id>")
            return
        if target in session_attachments:
            session_attachments.remove(target)
        from butter.attachments.store import AttachmentStore

        deleted = AttachmentStore(agent.workspace_root).delete(
            target, audit_logger=getattr(agent, "audit_logger", None)
        )
        print(f"[detach] Removed '{target}'." if deleted else f"[detach] '{target}' not found.")

    def _cmd_clear(_arg: str) -> None:
        nonlocal live, session_id
        new_id = store.create_session_id()
        session_id = new_id
        agent.messages = []
        live = LiveSession(
            store,
            new_id,
            provider=str(getattr(agent.provider, "name", provider_name)),
            model=str(getattr(agent.provider, "model", None) or model_name),
        )
        agent.on_message = live.persist
        store.prune_old_sessions(protected={new_id})
        print(
            f"[session] Cleared. Started new session {new_id}. "
            "Mode, grants, rules and provider are kept."
        )

    def _cmd_resume(arg: str) -> None:
        nonlocal live, session_id
        if turn_running:
            print("Error: Cannot /resume while a turn is running.", file=sys.stderr)
            return
        if not arg:
            print("Usage: /resume <id> (use /sessions to list IDs)")
            return
        try:
            target_id = resolve_resume_id(store, arg)
            resumed_new = load_session_for_resume(store, target_id, agent.workspace_root)
        except SessionSelectionError as err:
            print(f"Error: {err}", file=sys.stderr)
            return
        session_id = target_id
        agent.messages = list(resumed_new.messages)
        live = LiveSession(
            store,
            session_id,
            provider=str(getattr(agent.provider, "name", provider_name)),
            model=str(getattr(agent.provider, "model", None) or model_name),
            messages=resumed_new.messages,
            legacy=resumed_new.legacy,
        )
        agent.on_message = live.persist
        store.prune_old_sessions(protected={session_id})
        print(f"[session] Resumed session {session_id} ({len(resumed_new.messages)} messages).")
        policy_now = agent.executor.policy
        mode_cur = policy_now.mode if isinstance(policy_now, PermissionEngine) else "custom"
        for line in resume_banner_lines(
            resumed_new,
            current_id=session_id,
            mode=mode_cur,
            provider=str(getattr(agent.provider, "name", provider_name)),
            model=str(getattr(agent.provider, "model", None) or model_name),
        ):
            print(line)
        for notice in resumed_new.notices:
            print(f"[session] {notice}")

    def _cmd_role(arg: str) -> None:
        from butter.roles import RoleSettings, save_role_settings

        rs = getattr(agent, "_role_settings", None)
        if not isinstance(rs, RoleSettings):
            rs = RoleSettings()
            setattr(agent, "_role_settings", rs)
        parts = arg.strip().split()
        if not parts:
            for row in rs.model_entries():
                print(f"  {row['role']:<10} {row['provider']}:{row['id']}")
            return
        if len(parts) < 3:
            print("Usage: /role [ask|planner|worker|reviewer] <provider> <model> [--save]")
            return
        save_flag = "--save" in parts
        clean_parts = [p for p in parts if p != "--save"]
        try:
            rs.set_role(clean_parts[0], clean_parts[1], clean_parts[2])
        except ValueError as exc:
            print(f"[role] {exc}")
            return
        ep = rs.get_role(clean_parts[0])
        print(f"[role] {clean_parts[0]} -> {ep.provider}:{ep.model} (applies next turn)")
        if save_flag:
            dest = save_role_settings(rs, agent.workspace_root / ".butter" / "config.toml")
            print(f"[role] Saved to {dest}")

    def _cmd_settings(arg: str) -> None:
        from butter.attachments.ocr import is_ocr_available
        from butter.attachments.store import AttachmentStore
        from butter.mcp.presets import list_mcp_servers_summary
        from butter.roles import RoleSettings, save_role_settings
        from butter.web.setup import managed_searxng_status

        rs = getattr(agent, "_role_settings", None)
        if not isinstance(rs, RoleSettings):
            rs = RoleSettings()
            setattr(agent, "_role_settings", rs)
        data = rs.to_dict()
        win = int(getattr(agent.config, "context_window_tokens", 8192) or 8192)
        pol_mode = getattr(agent.executor.policy, "mode", "ask")
        sx = managed_searxng_status()
        att_cnt = len(AttachmentStore(agent.workspace_root).list_attachments())
        mcp_cnt = len(list_mcp_servers_summary(agent.workspace_root))
        print(f"[settings] interaction mode: {data['mode']} | permissions: {pol_mode}")
        print(
            f"[settings] context window: {win:,} tok"
            + (" (lean tier)" if win <= 6144 else "")
        )
        print(f"[settings] search: SearXNG={sx['status']} | fallback=ddgs")
        print(
            f"[settings] attachments: {att_cnt} stored (25 MB/file, 100 MB store) | "
            f"OCR={'ready' if is_ocr_available() else 'not installed'}"
        )
        print(f"[settings] MCP servers: {mcp_cnt} configured")
        print(
            f"[settings] planner: mode={data['planner']['mode']} "
            f"approve={data['planner']['approve']} review={data['planner']['review']}"
        )
        for row in rs.model_entries():
            print(f"  {row['role']:<10} {row['provider']}:{row['id']}")
        if arg.strip() == "--save":
            dest = save_role_settings(rs, agent.workspace_root / ".butter" / "config.toml")
            print(f"[settings] Saved to {dest}")

    def _cmd_connect(arg: str) -> None:
        from butter.providers.keys import save_secret

        target = arg.strip().lower()
        if not target:
            target = read_input(
                "Provider to connect (gemini / deepseek / openai / tavily / exa): "
            ).strip().lower()
        if not target:
            print("Usage: /connect <provider>")
            return
        key_fn = key_input_fn if key_input_fn is not None else getpass.getpass
        secret = key_fn(f"API key for '{target}' (hidden): ").strip()
        if not secret:
            print(f"[connect] No key entered for '{target}'.")
            return
        dest = save_secret(target, secret)
        print(f"[connect] Saved '{target}' key to {dest} (never echoed).")
        if target in ("tavily", "exa"):
            web_tool = agent.executor.registry.get("web_search")
            if web_tool is not None:
                setattr(web_tool, f"_{target}_api_key", secret)
                setattr(web_tool, "search_backend", target)
                setattr(web_tool, "_backend", None)

    def _cmd_sessions(_arg: str) -> None:
        summaries = store.list_session_summaries(limit=20)
        print(format_sessions_list(summaries, live.session_id, agent.workspace_root))

    def _cmd_undo(arg: str) -> None:
        trimmed = arg.strip()
        if trimmed == "--task" or trimmed.startswith("--task "):
            task_ref = trimmed[len("--task") :].strip() or None
            handle_undo_task_command(
                active_backup_store, task_id=task_ref, input_fn=read_input
            )
            return
        if trimmed:
            print("Usage: /undo or /undo --task [task-id]")
            return
        from butter.tools.baselines import BaselineStore

        sid = str(getattr(agent, "_session_id", "") or "default")
        bstore = BaselineStore(agent.workspace_root, session_id=sid)
        if bstore.list_pending():
            res = bstore.reject_last_message()
            if res.get("ok"):
                print(f"[undo] Reverted {res.get('rejected', 1)} file(s) from baseline.")
                return
            if res.get("conflicts"):
                print(f"[undo] Conflict on {', '.join(res['conflicts'])}; keeping manual edits.")
                return
        handle_undo_command(active_backup_store, input_fn=read_input)

    def _cmd_expand(_arg: str) -> None:
        if last_tool_output is None:
            print("No tool output to expand.")
        elif _should_use_tui(plain=plain):
            exp_renderer = RichRenderer(
                verbose=verbose, extra_secrets=_provider_secrets(agent)
            )
            exp_renderer.last_tool_title = last_tool_title
            exp_renderer.last_tool_output = last_tool_output
            exp_renderer.expand_last()
        else:
            print(f"--- {last_tool_title or 'Tool'} [expanded] ---")
            print(last_tool_output)

    def _cmd_log(arg: str) -> None:
        tokens = arg.strip().split()
        if tokens:
            from butter.planner.report import format_log_summary, read_audit_records

            actor_f = ""
            task_f = ""
            unit_f = ""
            last_only = False
            idx = 0
            while idx < len(tokens):
                tok = tokens[idx]
                if tok == "--last":
                    last_only = True
                elif tok == "--actor" and idx + 1 < len(tokens):
                    idx += 1
                    actor_f = tokens[idx]
                elif tok == "--task" and idx + 1 < len(tokens):
                    idx += 1
                    task_f = tokens[idx]
                elif tok == "--unit" and idx + 1 < len(tokens):
                    idx += 1
                    unit_f = tokens[idx]
                idx += 1
            log_dir = agent.workspace_root / ".butter" / "log"
            records = read_audit_records(
                log_dir, actor=actor_f, task_id=task_f, unit_id=unit_f
            )
            print(format_log_summary(records, last_only=last_only))
            return
        logger = agent.executor.audit_logger
        log_file = logger.log_path if logger is not None else None
        if log_file is None or not log_file.exists():
            log_dir = agent.workspace_root / ".butter" / "log"
            print(f"Audit log directory: {log_dir.as_posix()} (no active log file yet)")
            return
        print(f"Audit log: {log_file.as_posix()}")
        lines = log_file.read_text(encoding="utf-8", errors="replace").splitlines()
        for tail_line in lines[-10:]:
            print(f"  {tail_line}")

    def _cmd_doctor(_arg: str) -> None:
        handle_doctor_command(agent)

    def _cmd_usage(arg: str) -> None:
        handle_usage_command(agent, arg)

    def _cmd_exit(_arg: str) -> bool:
        print("Goodbye!")
        return False

    slash_registry.register("/help", "/help", "Show available slash commands", _cmd_help)
    slash_registry.register(
        "/tools", "/tools [select]", "List active tools or select MCP tools", _cmd_tools
    )
    slash_registry.register("/rules", "/rules", "Show active rules and token budget", _cmd_rules)
    slash_registry.register(
        "/skills",
        "/skills [show]",
        "Show context-adaptive skills and active tiers",
        _cmd_skills,
    )
    slash_registry.register(
        "/editor",
        "/editor",
        "Reload editor context from .butter/editor-context.json",
        _cmd_editor,
    )
    slash_registry.register("/rule", "/rule <text>", "Add a session rule", _cmd_rule)
    slash_registry.register(
        "/remember", "/remember <text>", "Save a project memory fact", _cmd_remember
    )
    slash_registry.register(
        "/memory",
        "/memory [show <id>|edit <id>|tag <id> add|remove <tags>|prune]",
        "Inspect project memory facts",
        _cmd_memory,
    )
    slash_registry.register(
        "/forget", "/forget <id>", "Delete a project memory fact by ID", _cmd_forget
    )
    slash_registry.register(
        "/mode",
        "/mode [name] | /mode planner [off|auto|always]",
        "Show or switch permission or planner mode",
        _cmd_mode,
    )
    slash_registry.register(
        "/planner",
        "/planner [status|consent|revoke|preview [task]|test]",
        "Show planner status, consent, preview, or test",
        _cmd_planner,
    )
    slash_registry.register(
        "/plan",
        "/plan [history|edit <unit> [description]]",
        "Show the active plan, plan history, or edit a plan unit",
        _cmd_plan,
    )
    slash_registry.register(
        "/provider", "/provider [name]", "Show or switch provider", _cmd_provider
    )
    slash_registry.register(
        "/connect",
        "/connect [provider]",
        "Save an API key for a cloud or search provider",
        _cmd_connect,
    )
    slash_registry.register(
        "/role",
        "/role [name] [provider] [model] [--save]",
        "Show or switch per-role provider and model",
        _cmd_role,
    )
    slash_registry.register(
        "/settings",
        "/settings [--save]",
        "Show or save mode, planner, and role settings",
        _cmd_settings,
    )
    slash_registry.register("/model", "/model [name]", "Show or switch model", _cmd_model)
    slash_registry.register("/models", "/models", "List active model and presets", _cmd_models)
    slash_registry.register(
        "/mcp", "/mcp [restart [name]]", "List or restart MCP servers", _cmd_mcp
    )
    slash_registry.register("/config", "/config", "Show effective configuration", _cmd_config)
    slash_registry.register(
        "/context", "/context [tokens]", "Show or set context window token budget", _cmd_context
    )
    slash_registry.register(
        "/ctx", "/ctx <tokens>", "Set context window tokens (e.g. /ctx 16384)", _cmd_context
    )
    slash_registry.register("/compact", "/compact", "Compact conversation history", _cmd_compact)
    slash_registry.register(
        "/attach", "/attach <path>...", "Attach files to the next prompt", _cmd_attach
    )
    slash_registry.register(
        "/attachments", "/attachments", "List stored workspace attachments", _cmd_attachments
    )
    slash_registry.register(
        "/detach", "/detach <id>", "Detach and remove an attachment", _cmd_detach
    )
    slash_registry.register("/clear", "/clear", "Start a fresh session", _cmd_clear)
    slash_registry.register("/resume", "/resume <id>", "Resume a saved session by ID", _cmd_resume)
    slash_registry.register("/sessions", "/sessions", "List saved sessions", _cmd_sessions)
    slash_registry.register(
        "/undo",
        "/undo [--task [id]]",
        "Undo the last file write/edit, or a whole task",
        _cmd_undo,
    )
    slash_registry.register("/expand", "/expand", "Expand the last tool output", _cmd_expand)
    slash_registry.register("/log", "/log", "Show audit log path and recent entries", _cmd_log)
    slash_registry.register(
        "/doctor", "/doctor", "Show diagnostics and recovery hints", _cmd_doctor
    )
    slash_registry.register(
        "/usage",
        "/usage [--week]",
        "Show token and cost usage by actor and model",
        _cmd_usage,
    )
    slash_registry.register(
        "/preset", "/preset [name]", "Show or apply a model preset", _cmd_preset
    )
    slash_registry.register(
        "/grants", "/grants [clear]", "Show or clear session grants", _cmd_grants
    )
    work_mode = "plan" if (planner is not None and planner.mode == "always") else "chat"

    def _cmd_modes(arg: str) -> None:
        nonlocal work_mode
        from butter.roles import (
            VALID_SEARCH_BACKENDS,
            CustomMode,
            RoleEndpoint,
            load_custom_modes,
            save_custom_mode,
            validate_mode_id,
        )

        cleaned = arg.strip()
        if cleaned.lower().startswith("create "):
            parts = [p.strip() for p in cleaned[7:].split("|") if p.strip()]
            if not parts:
                print(
                    "[modes] Usage: /modes create <id> | plan=<prov:model> | "
                    "research=<prov:model> | search=<searxng|ddgs|tavily|exa|none> | "
                    "work=<prov:model> | review=<prov:model>"
                )
                return
            try:
                slug = validate_mode_id(parts[0])
            except ValueError as exc:
                print(f"[modes] Invalid mode id: {exc}")
                return

            def _parse_ep(val: str, def_p: str, def_m: str) -> RoleEndpoint:
                if ":" in val:
                    p, m = val.split(":", 1)
                    return RoleEndpoint(p.strip().lower() or def_p, m.strip() or def_m)
                return RoleEndpoint(def_p, val.strip() or def_m)

            plan_ep = RoleEndpoint("ollama", "qwen2.5-coder:7b")
            res_ep = RoleEndpoint("ollama", "qwen2.5-coder:3b")
            work_ep = RoleEndpoint("ollama", "qwen2.5-coder:3b")
            rev_ep = RoleEndpoint("ollama", "qwen2.5-coder:7b")
            backend = "none"
            label = slug
            for item in parts[1:]:
                if "=" not in item:
                    continue
                k, v = [x.strip() for x in item.split("=", 1)]
                kl = k.lower()
                if kl in ("plan", "planner"):
                    plan_ep = _parse_ep(v, "ollama", "qwen2.5-coder:7b")
                elif kl in ("research", "researcher"):
                    res_ep = _parse_ep(v, "ollama", "qwen2.5-coder:3b")
                elif kl in ("work", "worker", "agent"):
                    work_ep = _parse_ep(v, "ollama", "qwen2.5-coder:3b")
                elif kl in ("review", "reviewer", "end"):
                    rev_ep = _parse_ep(v, "ollama", "qwen2.5-coder:7b")
                elif kl in ("search", "search_backend"):
                    b = v.lower()
                    backend = b if b in VALID_SEARCH_BACKENDS else "none"
                elif kl == "label":
                    label = v or slug
            mode = CustomMode(
                id=slug,
                label=label,
                planner=plan_ep,
                researcher=res_ep,
                worker=work_ep,
                reviewer=rev_ep,
                search_backend=backend,
                preset=False,
            )
            save_custom_mode(mode, agent.workspace_root / ".butter" / "modes.toml")
            print(f"[modes] Saved custom mode '{slug}' in .butter/modes.toml.")
            return

        modes = load_custom_modes(agent.workspace_root)
        target = cleaned.lower()
        if target:
            matches = [m for m in modes if m.id == target]
            if not matches and target not in ("chat", "plan", "research"):
                print(f"[modes] Unknown mode '{target}'. Use /modes to list.")
                return
            work_mode = target
            if planner is not None and target in ("chat", "plan", "research"):
                planner.mode = "always" if work_mode == "plan" else "off"
            print(f"[modes] Active mode is now '{target}'.")
            return
        print("[modes] Available orchestration modes:")
        for m in modes:
            tag = "preset" if m.preset else "custom"
            act = " (active)" if m.id == work_mode else ""
            print(
                f"  - {m.id} ({tag}){act}: {m.label}\n"
                f"    Plan: {m.planner.provider}:{m.planner.model}, "
                f"Research: {m.researcher.provider}:{m.researcher.model}, "
                f"Build: {m.worker.provider}:{m.worker.model}, "
                f"Review: {m.reviewer.provider}:{m.reviewer.model}, "
                f"Search: {m.search_backend}"
            )
        print(
            "Switch: /modes <id>  |  Create: /modes create my-mode | "
            "plan=ollama:qwen2.5-coder:7b | search=searxng"
        )

    slash_registry.register(
        "/modes",
        "/modes [id]",
        "List or switch orchestration modes",
        _cmd_modes,
    )
    slash_registry.register("/exit", "/exit", "Exit Butter", _cmd_exit)
    slash_registry.register("/quit", "/quit", "Exit Butter", _cmd_exit)

    if (
        _should_use_tui(plain=plain)
        and input_fn is None
        and sys.stdin.isatty()
        and sys.stdout.isatty()
        and not os.environ.get("BUTTER_NO_FULLSCREEN_TUI")
    ):
        from io import StringIO

        from butter.ui.fullscreen import FullScreenStatus, run_fullscreen_tui

        perm_level = "ask"

        def _sync_policy_and_planner() -> None:
            pol = agent.executor.policy
            if isinstance(pol, PermissionEngine):
                if perm_level in ("auto", "full"):
                    pol.mode = "trusted"
                elif perm_level == "locked":
                    pol.mode = "locked"
                else:
                    pol.mode = "ask"
            if planner is not None:
                planner.mode = "always" if work_mode == "plan" else "off"

        def _tui_status() -> FullScreenStatus:
            pname = str(getattr(agent.provider, "name", provider_name))
            mname = str(getattr(agent.provider, "model", None) or model_name)
            pmode = "on" if work_mode == "plan" else "off"
            report = compute_context_budget(
                agent, window_tokens=agent.config.context_window_tokens
            )
            pct = (
                round((report.total_used_tokens / report.window_tokens) * 100)
                if report.window_tokens > 0
                else 0
            )
            tok_str = f"tokens: {report.total_used_tokens:,}/{report.window_tokens:,} ({pct}%)"
            return FullScreenStatus(
                mode=work_mode,
                permission=perm_level,
                provider=pname,
                model=mname,
                planner_mode=pmode,
                tokens_text=tok_str,
                workspace=str(agent.workspace_root),
            )

        def _tui_cycle_mode() -> None:
            nonlocal work_mode
            from butter.roles import load_custom_modes

            custom_ids = [m.id for m in load_custom_modes(agent.workspace_root)]
            order = ["chat", "plan", "research", *custom_ids]
            cur = work_mode if work_mode in order else "chat"
            work_mode = order[(order.index(cur) + 1) % len(order)]
            _sync_policy_and_planner()

        def _tui_cycle_permission() -> None:
            nonlocal perm_level
            order = ("ask", "auto", "full", "locked")
            cur = perm_level if perm_level in order else "ask"
            perm_level = order[(order.index(cur) + 1) % len(order)]
            _sync_policy_and_planner()

        active_cancel: threading.Event | None = None

        def _tui_stop() -> None:
            if active_cancel is not None:
                active_cancel.set()

        def _tui_submit(text: str) -> bool:
            nonlocal active_cancel, work_mode
            if text.lower() in ("exit", "quit"):
                return True
            if text.strip().lower().startswith("/modes "):
                from butter.roles import load_custom_modes

                chosen = text.strip().split(None, 1)[1].strip().lower()
                cids = {m.id for m in load_custom_modes(agent.workspace_root)}
                if chosen in ("chat", "plan", "research") or chosen in cids:
                    work_mode = chosen
                    _sync_policy_and_planner()
                    agent.event_bus.emit(
                        ContextNotice(message=f"[modes] Switched work mode to '{chosen}'.")
                    )
                    return False
            buf = StringIO()
            prev_out = sys.stdout
            sys.stdout = buf
            try:
                handled, should_exit, unknown_cmds = slash_registry.dispatch_lines(text)
                for cmd_name in unknown_cmds:
                    print(
                        format_user_error(
                            f"Unknown command '{cmd_name}'.",
                            kind="unknown_slash_command",
                        )
                    )
            finally:
                sys.stdout = prev_out
            captured = buf.getvalue().strip()
            if captured:
                agent.event_bus.emit(ContextNotice(message=captured))
            if handled:
                return should_exit
            active_cancel = threading.Event()
            changed_in_turn: list[str] = []

            def _collect_changed(ev: Any) -> None:
                from butter.ui.events import ToolFinished

                if isinstance(ev, ToolFinished) and ev.result.changed_files:
                    for fp in ev.result.changed_files:
                        if fp not in changed_in_turn:
                            changed_in_turn.append(fp)

            unsub_chg = agent.event_bus.subscribe(_collect_changed)
            if session_attachments:
                from butter.attachments.fit import fit_attachments_to_context
                from butter.attachments.store import AttachmentStore

                att_store = AttachmentStore(agent.workspace_root)
                metas = [
                    att_m
                    for aid in session_attachments
                    if (att_m := att_store.load_meta(aid)) is not None
                ]
                session_attachments.clear()
                if metas:
                    win = int(getattr(agent.config, "context_window_tokens", 8192) or 8192)
                    fit = fit_attachments_to_context(
                        att_store,
                        metas,
                        window_tokens=win,
                        fixed_overhead_tokens=min(2000, int(win * 0.2)),
                        output_reserve_tokens=round(win * 0.15),
                        query=text,
                    )
                    parts = [p for p in (fit.pinned_summary, fit.content, text) if p]
                    text = "\n\n".join(parts)

            try:
                from butter.roles import load_custom_modes

                custom_map = {m.id: m for m in load_custom_modes(agent.workspace_root)}
                if work_mode in custom_map:
                    cm = custom_map[work_mode]
                    agent.event_bus.emit(
                        ContextNotice(
                            message=(
                                f"[orchestrate] Running '{cm.label}' "
                                f"(plan={cm.planner.model}, work={cm.worker.model})"
                            )
                        )
                    )
                    agent.run(text, cancel_event=active_cancel)
                    return False
                is_planned = work_mode == "plan"
                is_research = work_mode == "research"
                if is_planned or is_research:
                    import re

                    from butter.core import Message
                    from butter.ui.events import (
                        ProviderCallFinished,
                        ProviderCallStarted,
                        TaskFinished,
                    )
                    from butter.ui.fullscreen import PlanUpdated

                    steps: list[str] = []
                    if is_research:
                        agent.event_bus.emit(
                            ProviderCallStarted(label="Planning research queries")
                        )
                        try:
                            plan_resp = agent.provider.chat(
                                messages=[
                                    Message(
                                        role="user",
                                        content=(
                                            "List 1 to 4 specific things to search or inspect "
                                            "(format: '1. <query>', one line each, NO prose) "
                                            f"to research: {text}"
                                        ),
                                    )
                                ],
                                tools=None,
                                cancel=active_cancel,
                            )
                        finally:
                            agent.event_bus.emit(ProviderCallFinished())
                        raw_q = (plan_resp.message.content or "").strip()
                        for ln in raw_q.splitlines():
                            m = re.match(r"^\s*\d+[.)]\s+(.+)$", ln)
                            if m:
                                cleaned = m.group(1).strip().strip("*")
                                if cleaned:
                                    steps.append(cleaned)
                        steps = steps[:4]
                        if not steps:
                            steps = [f"Search workspace and web for: {text}"]
                    else:
                        agent.event_bus.emit(ProviderCallStarted(label="Creating plan steps"))
                        try:
                            plan_outcome = (
                                planner.plan_task(text) if planner is not None else None
                            )
                            if plan_outcome is None or plan_outcome.status in (
                                "failed",
                                "not-planned",
                            ):
                                plan_resp = agent.provider.chat(
                                    messages=[
                                        Message(
                                            role="user",
                                            content=(
                                                "Output ONLY 3 to 5 short numbered action steps "
                                                "(format: '1. <action>'), one line each, "
                                                f"NO code blocks and NO prose, for: {text}"
                                            ),
                                        )
                                    ],
                                    tools=None,
                                    cancel=active_cancel,
                                )
                                local_plan = (plan_resp.message.content or "").strip()
                                for ln in local_plan.splitlines():
                                    m = re.match(r"^\s*\d+[.)]\s+(.+)$", ln)
                                    if m:
                                        cleaned = m.group(1).strip().strip("*")
                                        if cleaned:
                                            steps.append(cleaned)
                                steps = steps[:5]
                            elif plan_outcome.message:
                                agent.event_bus.emit(ContextNotice(message=plan_outcome.message))
                        finally:
                            agent.event_bus.emit(ProviderCallFinished())

                    if steps:
                        from butter.ui.events import ToolFinished

                        label = "research" if is_research else "plan"
                        all_steps = [*steps, "Final overview & tool summary"]
                        agent.event_bus.emit(
                            ContextNotice(
                                message=(
                                    f"[{label}] {len(all_steps)} steps queued (see Plan sidebar)."
                                )
                            )
                        )
                        statuses = ["pending"] * len(all_steps)
                        total_tools = 0
                        tui_tool_logs: list[str] = []
                        tui_step_notes: list[str] = []

                        def _tui_log_tool(ev: Any) -> None:
                            if isinstance(ev, ToolFinished):
                                st_tag = "ok" if ev.result.ok else "failed"
                                first_ln = (
                                    str(ev.result.output or "").strip().splitlines()
                                    or ["(no output)"]
                                )[0][:140]
                                tui_tool_logs.append(f"- `{ev.call.name}` ({st_tag}): {first_ln}")

                        unsub_tl = agent.event_bus.subscribe(_tui_log_tool)
                        try:
                            for idx, step_text in enumerate(steps):
                                if active_cancel.is_set():
                                    break
                                statuses[idx] = "active"
                                agent.event_bus.emit(
                                    PlanUpdated(
                                        steps=tuple(zip(statuses, all_steps, strict=True))
                                    )
                                )
                                step_res = agent.run(
                                    f"Execute Step {idx + 1}/{len(steps)} now: "
                                    f"{step_text}\nOverall goal: {text}",
                                    cancel_event=active_cancel,
                                )
                                total_tools += int(getattr(step_res, "tool_calls_count", 0) or 0)
                                tui_step_notes.append(f"- Step {idx + 1}: {step_text}")
                                if active_cancel.is_set():
                                    break
                                statuses[idx] = "done"
                                agent.event_bus.emit(
                                    PlanUpdated(
                                        steps=tuple(zip(statuses, all_steps, strict=True))
                                    )
                                )
                                agent.event_bus.emit(
                                    ContextNotice(
                                        message=f"[{label}] Step {idx + 1}/{len(steps)} completed."
                                    )
                                )
                        finally:
                            unsub_tl()
                        if active_cancel.is_set():
                            agent.event_bus.emit(
                                TaskFinished(
                                    reason="cancelled",
                                    turns=len(all_steps),
                                    tool_calls_count=total_tools,
                                    text="Stopped by user.",
                                )
                            )
                        else:
                            statuses[-1] = "active"
                            agent.event_bus.emit(
                                PlanUpdated(
                                    steps=tuple(zip(statuses, all_steps, strict=True))
                                )
                            )
                            found_urls: list[str] = []
                            for msg_item in agent.messages:
                                for u in re.findall(
                                    r"https?://[^\s)>\]\"']+", str(msg_item.content or "")
                                ):
                                    if u not in found_urls:
                                        found_urls.append(u)
                            tools_md = (
                                "\n".join(tui_tool_logs[:20])
                                if tui_tool_logs
                                else "- (no tool calls)"
                            )
                            summary_prompt = (
                                f"Write a concise Markdown overview for goal: {text}\n"
                                f"Steps:\n" + "\n".join(tui_step_notes) + "\n"
                                f"Tools & outputs:\n{tools_md}\n"
                                "Summarize what was done/found and key results."
                            )
                            agent.event_bus.emit(
                                ProviderCallStarted(label="Final overview & tool summary")
                            )
                            final_text = ""
                            try:
                                final_resp = agent.provider.chat(
                                    messages=[Message(role="user", content=summary_prompt)],
                                    tools=None,
                                    cancel=active_cancel,
                                )
                                final_text = (final_resp.message.content or "").strip()
                            except Exception:
                                final_text = ""
                            finally:
                                agent.event_bus.emit(ProviderCallFinished())
                            if not final_text:
                                final_text = "Completed:\n" + "\n".join(tui_step_notes)
                            if is_research and found_urls:
                                links_block = "\n".join(f"- {u}" for u in found_urls[:10])
                                final_text = f"{final_text}\n\n### Sources\n{links_block}"
                            statuses[-1] = "done"
                            agent.event_bus.emit(
                                PlanUpdated(
                                    steps=tuple(zip(statuses, all_steps, strict=True))
                                )
                            )
                            agent.event_bus.emit(
                                TaskFinished(
                                    reason="done",
                                    turns=len(all_steps),
                                    tool_calls_count=total_tools,
                                    text=final_text,
                                )
                            )
                    else:
                        agent.run(text, cancel_event=active_cancel)
                else:
                    agent.run(text, cancel_event=active_cancel)
                if perm_level == "auto" and changed_in_turn:
                    from butter.ui.fullscreen import AutoReviewNeeded

                    tid = active_backup_store.current_task_id() or ""
                    agent.event_bus.emit(
                        AutoReviewNeeded(files=tuple(changed_in_turn), task_id=tid)
                    )
            except Exception as exc:
                from butter.ui.events import ErrorEvent, TaskFinished

                agent.event_bus.emit(ErrorEvent(message=str(exc)))
                agent.event_bus.emit(
                    TaskFinished(
                        reason="error",
                        turns=0,
                        tool_calls_count=0,
                        text=f"Error: {exc}",
                    )
                )
            finally:
                unsub_chg()
                active_cancel = None
            return False

        def _tui_new_session() -> None:
            buf = StringIO()
            prev_out = sys.stdout
            sys.stdout = buf
            try:
                _cmd_clear("")
            finally:
                sys.stdout = prev_out
            msg = buf.getvalue().strip()
            if msg:
                agent.event_bus.emit(ContextNotice(message=msg))

        from queue import Queue

        from butter.ui.events import PermissionNeeded

        prev_prompt_fn = agent.executor.prompt_fn

        def _tui_prompt_fn(req: NeedsAsk) -> PromptChoice:
            if perm_level in ("auto", "full") and req.risk.value in ("write", "exec"):
                return "y"
            reply_q: Queue[PromptChoice] = Queue()
            agent.event_bus.emit(
                PermissionNeeded(
                    preview=req.preview,
                    risk=req.risk,
                    tool_name=req.tool_name,
                    reply=reply_q,
                )
            )
            return reply_q.get()

        def _tui_sessions() -> list[tuple[str, str, bool]]:
            summaries = store.list_session_summaries(limit=4)
            out: list[tuple[str, str, bool]] = []
            for s in summaries:
                sid = str(s.id)
                label = (s.title[:14].strip() if s.title else "") or s.short_id
                out.append((sid, label, sid == live.session_id))
            if not any(active for _, _, active in out):
                cur = str(live.session_id)
                out.insert(0, (cur, cur[-6:] if len(cur) > 6 else cur, True))
            return out[:4]

        def _tui_select_session(target_id: str) -> list[tuple[str, str]]:
            buf = StringIO()
            prev_out = sys.stdout
            sys.stdout = buf
            try:
                _cmd_resume(target_id)
            finally:
                sys.stdout = prev_out
            msg = buf.getvalue().strip()
            if msg:
                agent.event_bus.emit(ContextNotice(message=msg))
            return [
                (m.role, m.content)
                for m in agent.messages
                if m.role in ("user", "assistant") and m.content
            ]

        def _tui_models() -> list[Any]:
            from butter.providers.discovery import discover_all_models

            o_url = (
                loaded_config.config.ollama_url
                if loaded_config is not None
                else "http://127.0.0.1:11434"
            )
            m_dir = (
                Path(loaded_config.config.llama_models_dir)
                if loaded_config is not None and loaded_config.config.llama_models_dir
                else None
            )
            return discover_all_models(o_url, models_dir=m_dir)

        def _tui_save_key(pname: str, secret: str) -> str:
            from butter.providers.keys import save_secret

            dest = save_secret(pname, secret)
            if pname in ("tavily", "exa"):
                web_tool = agent.executor.registry.get("web_search")
                if web_tool is not None:
                    setattr(web_tool, f"_{pname}_api_key", secret)
                    setattr(web_tool, "search_backend", pname)
                    setattr(web_tool, "_backend", None)
            return f"Saved '{pname}' key to {dest} (never echoed)."

        def _tui_select_model(choice: Any) -> bool:
            from butter.providers.keys import resolve_api_key

            pname = str(choice.provider).strip().lower()
            mname = str(choice.model).strip()
            if requires_api_key(pname) and not resolve_api_key(pname).api_key:
                return False
            key_fn = key_input_fn if key_input_fn is not None else getpass.getpass
            buf = StringIO()
            prev_out = sys.stdout
            sys.stdout = buf
            try:
                cur_prov = str(getattr(agent.provider, "name", "")).strip().lower()
                if pname == cur_prov and pname == "ollama":
                    _cmd_model(mname)
                elif pname == "llama":
                    _cmd_provider(f"llama {mname}")
                else:
                    _switch_provider(
                        agent,
                        pname,
                        mname,
                        None,
                        sys.stdout,
                        read_input,
                        key_fn,
                        loaded_config,
                        "/models",
                    )
            finally:
                sys.stdout = prev_out
            msg = buf.getvalue().strip()
            if msg:
                agent.event_bus.emit(ContextNotice(message=msg))
            return True

        def _tui_toggle_planner() -> None:
            if planner is None:
                return
            planner.mode = "off" if planner.mode != "off" else "always"
            agent.event_bus.emit(ContextNotice(message=f"[planner] mode: {planner.mode}"))

        def _tui_auto_undo(tid: str) -> str:
            if tid:
                restored, skipped = active_backup_store.restore_task(tid)
                if restored:
                    return f"[undo] Reverted {len(restored)} file change(s) from last turn."
                if skipped:
                    return f"[undo] Skipped {len(skipped)} externally modified file(s)."
            latest = active_backup_store.restore_latest()
            if latest is not None:
                return f"[undo] Restored {latest.target_path} (backup #{latest.id})."
            return "[undo] Nothing to revert."

        agent.executor.prompt_fn = _tui_prompt_fn
        try:
            run_fullscreen_tui(
                event_bus=agent.event_bus,
                slash_registry=slash_registry,
                on_submit=_tui_submit,
                status_fn=_tui_status,
                on_cycle_mode=_tui_cycle_mode,
                on_cycle_permission=_tui_cycle_permission,
                on_new_session=_tui_new_session,
                sessions_fn=_tui_sessions,
                on_select_session=_tui_select_session,
                models_fn=_tui_models,
                on_select_model=_tui_select_model,
                on_save_key=_tui_save_key,
                on_stop=_tui_stop,
                on_toggle_planner=_tui_toggle_planner,
                on_auto_undo=_tui_auto_undo,
            )
        finally:
            agent.executor.prompt_fn = prev_prompt_fn
        return 0

    pending_editor_context = editor_context
    while True:
        try:
            user_input = read_input("butter> ").strip()
        except (KeyboardInterrupt, EOFError):
            print("\nExiting Butter.")
            break

        if not user_input:
            continue

        if user_input.lower() in ("exit", "quit"):
            print("Goodbye!")
            break

        handled, should_exit, unknown_cmds = slash_registry.dispatch_lines(user_input)
        if handled:
            for cmd_name in unknown_cmds:
                print(
                    format_user_error(
                        f"Unknown command '{cmd_name}'.",
                        kind="unknown_slash_command",
                    )
                )
            if should_exit:
                break
            continue

        if planner is not None and planner.mode == "always":
            plan_outcome = planner.plan_task(user_input)
            if plan_outcome.message:
                print(plan_outcome.message)
            if plan_outcome.status not in ("failed", "not-planned"):
                continue
            print(
                "[planner] Planning failed once; this task continues solo.",
                file=sys.stderr,
            )

        unsub: Callable[[], None] | None = None
        unsub_capture: Callable[[], None] | None = None
        renderer: TerminalStreamRenderer | RichRenderer | None = None
        turn_running = True
        try:
            turn_secrets = _provider_secrets(agent)
            renderer = (
                RichRenderer(verbose=verbose, extra_secrets=turn_secrets)
                if _should_use_tui(plain=plain)
                else TerminalStreamRenderer(verbose=verbose, extra_secrets=turn_secrets)
            )
            cancel_event = threading.Event()
            unsub = agent.event_bus.subscribe(renderer.on_event)

            def _capture_last_tool(event: Any) -> None:
                nonlocal last_tool_title, last_tool_output
                if hasattr(event, "result") and hasattr(event, "call"):
                    status = "ok" if event.result.ok else "failed"
                    last_tool_title = f"{event.call.name} ({status})"
                    last_tool_output = mask_secrets(event.result.output, turn_secrets)

            unsub_capture = agent.event_bus.subscribe(_capture_last_tool)
            # Ensure system prompt is present when resuming
            if agent.messages and agent.messages[0].role != "system":
                agent.messages.insert(
                    0, Message(role="system", content=agent.build_system_prompt())
                )

            turn_input = user_input
            if pending_editor_context:
                turn_input = f"{pending_editor_context}\n\n{user_input}"
                pending_editor_context = ""
            result = agent.run(
                turn_input,
                reset=False,
                cancel_event=cancel_event,
            )
            renderer.end_turn(result.text)
            if isinstance(renderer, RichRenderer):
                footer_model = getattr(agent.provider, "model", None) or agent.provider.name
                footer_mode = str(getattr(agent.executor.policy, "mode", "ask"))
                footer_tokens = agent.token_estimator.estimate_messages(
                    agent.messages, tools=agent._visible_tools(), model=footer_model
                )
                usage_text, usage_level = usage_footer_suffix(agent)
                renderer.render_footer(
                    tokens_used=footer_tokens,
                    window_tokens=agent.config.context_window_tokens,
                    mode=footer_mode,
                    provider_name=agent.provider.name,
                    model_name=footer_model,
                    suffix=footer_warning(
                        agent.memory_fact_count(), agent.config.memory_soft_cap
                    ),
                    usage_text=usage_text,
                    usage_level=usage_level,
                )
            # Every event was appended already; catch any missed message
            live.ensure()
        except KeyboardInterrupt:
            # Ctrl+C during generation cancels cleanly and returns to prompt
            cancel_event.set()
            if renderer is not None:
                renderer.on_cancel()
            live.ensure()
            continue
        except (OllamaConnectionError, OllamaModelNotFoundError, ProviderError) as exc:
            msg = format_user_error(
                exc, workspace_root=agent.workspace_root, extra_secrets=turn_secrets
            )
            print(f"\n{msg}\n", file=sys.stderr)
            if verbose:
                print(mask_secrets(traceback.format_exc(), turn_secrets), file=sys.stderr)
        except Exception as exc:
            msg = format_user_error(
                exc, workspace_root=agent.workspace_root, extra_secrets=turn_secrets
            )
            print(f"\n{msg}\n", file=sys.stderr)
            if verbose:
                print(mask_secrets(traceback.format_exc(), turn_secrets), file=sys.stderr)
        finally:
            turn_running = False
            if unsub is not None:
                unsub()
            if unsub_capture is not None:
                unsub_capture()

    return 0


def _url_host(value: str) -> str:
    """Return the lowercase hostname from a URL, or '' when missing."""
    raw = value.strip()
    parsed = urlparse(raw)
    host = parsed.hostname
    if host is None:
        parsed = urlparse("//" + raw)
        host = parsed.hostname
    return host.lower() if host else ""


def _log_cli_error(
    workspace_root: Path,
    exc: BaseException,
    kind: str,
    *,
    verbose: bool,
    extra_secrets: tuple[str, ...] = (),
) -> Path | None:
    """Lazily write a masked traceback to the audit log and optionally stderr."""
    tb_text = mask_secrets(traceback.format_exc(), extra_secrets)
    if verbose:
        print(tb_text, file=sys.stderr)
    try:
        logger = AuditLogger(workspace_root=workspace_root)
        logger.log_event(
            "cli_error",
            {
                "kind": kind,
                "error_type": type(exc).__name__,
                "traceback": tb_text,
            },
        )
        return logger.log_path
    except Exception:
        return None


MODEL_USAGE = """Usage: butter model <command>
  list                 Show registered models (name, quant, size, last used, tools)
  pull <repo[:quant]|url>  Download a GGUF model with resume and SHA-256 check
  rm <name>            Unregister a model and delete its GGUF file
  info <name>          Show one registry entry
  scan                 Register GGUF files found in the models folder
  suggest              Show small, curated model suggestions for this GPU
  tune <name>          Pick GPU layers and context, then run the tool-call self-test"""


def _model_registry(models_dir: str = "") -> ModelRegistry:
    """Build a registry using the configured models folder (default ~/.butter/models)."""
    folder = Path(models_dir).expanduser() if models_dir.strip() else None
    return ModelRegistry(models_dir=folder)


def _guarded_client(timeout: float = 30.0) -> httpx.Client:
    """Build an HTTP client that pins every connection to a validated address."""
    return httpx.Client(
        transport=build_guarded_transport(),
        timeout=timeout,
        follow_redirects=False,
        trust_env=False,
    )


def resolve_local_model(name: str, registry: ModelRegistry) -> ModelEntry:
    """Resolve a registered model name or a direct .gguf path to a registry entry."""
    text = name.strip()
    entry = registry.get(text)
    if entry is not None:
        if not entry.exists():
            raise ModelError(
                f"Registered model '{entry.name}' points to a missing file: {entry.path}. "
                "Run 'butter model pull' again or 'butter model scan'."
            )
        return entry
    candidate = Path(text).expanduser()
    if text.lower().endswith(".gguf") and candidate.is_file():
        return ModelEntry(
            name=candidate.stem,
            path=candidate.resolve().as_posix(),
            size_bytes=candidate.stat().st_size,
        )
    raise ModelError(
        f"No registered model named '{text}'. Run 'butter model list' or download one "
        "with 'butter model pull <repo:quant>'."
    )


def _progress_printer(output: TextIO) -> Callable[[int, int], None]:
    """Print a throttled download progress line."""
    state = {"last": 0.0}

    def report(done: int, total: int) -> None:
        now = time.monotonic()
        finished = total and done >= total
        if not finished and now - state["last"] < 0.5:
            return
        state["last"] = now
        if total:
            line = (
                f"\r[model] {100.0 * done / total:5.1f}%  "
                f"{done / 1e9:.2f}/{total / 1e9:.2f} GB"
            )
        else:
            line = f"\r[model] {done / 1e9:.2f} GB"
        output.write(line + ("\n" if finished else ""))
        output.flush()

    return report


def _pull_model(
    spec: str,
    *,
    registry: ModelRegistry,
    config_offline: bool,
    output: TextIO,
    input_fn: Callable[[str], str],
    hf_token: str = "",
    client: httpx.Client | None = None,
    resolver: Resolver | None = None,
    progress: Callable[[int, int], None] | None = None,
    config_no_web: bool = False,
) -> ModelEntry:
    """Resolve, confirm, download, verify, and register one model."""
    if config_offline or config_no_web:
        flag = "--offline" if config_offline else "--no-web"
        raise ModelError(
            f"Model downloads are refused by {flag}. Re-run without {flag} to download."
        )
    parsed_kind, payload = parse_model_spec(spec)
    owns_client = client is None
    http_client = client if client is not None else _guarded_client()
    try:
        if parsed_kind == "url":
            plan = prepare_url_plan(
                payload, registry=registry, client=http_client, resolver=resolver
            )
        else:
            repo, quant = payload.split("\x00", 1)
            plan = prepare_repo_plan(
                repo,
                quant,
                registry=registry,
                client=http_client,
                resolver=resolver,
                token=hf_token,
            )
        check_disk_space(plan)
        output.write(format_download_prompt(plan) + "\n")
        output.flush()
        try:
            answer = input_fn("Download this model? [y/n]: ").strip().lower()
        except (KeyboardInterrupt, EOFError):
            answer = "n"
        if answer not in ("y", "yes"):
            raise ModelError("Download cancelled.")
        reporter = progress if progress is not None else _progress_printer(output)
        download_file(
            plan, client=http_client, resolver=resolver, progress=reporter
        )
        entry = register_downloaded(plan, registry)
        output.write(
            f"[model] Registered '{entry.name}' ({entry.size_bytes / 1e9:.2f} GB) "
            f"at {entry.path}.\n"
        )
        output.flush()
        return entry
    finally:
        if owns_client:
            http_client.close()


def _tune_registered_model(
    entry: ModelEntry,
    *,
    registry: ModelRegistry,
    config: Any,
    workspace_root: Path,
    output: TextIO,
) -> int:
    """Run `butter model tune <name>`: probe settings, self-test, save values."""
    if str(config.llama_attach or "").strip():
        output.write(
            "Error: tune needs to start and stop its own llama-server; "
            "turn off llama.attach first.\n"
        )
        output.flush()
        return 2
    vram_mb, vram_source = detect_vram_mb(config.llama_vram_mb)
    output.write(
        f"[tune] VRAM {vram_mb} MB (source: {vram_source}); model "
        f"{entry.size_bytes / 1e9:.2f} GB; target ctx {entry.ctx}.\n"
    )
    output.flush()
    manager = LlamaServerManager(
        workspace_root=workspace_root,
        settings=LlamaSettings(
            binary=config.llama_binary,
            attach=config.llama_attach,
            ctx=entry.ctx,
            ngl=entry.ngl,
        ),
    )

    def probe(settings: Any) -> bool:
        manager.start(entry.path, ctx=settings.ctx, ngl=settings.ngl)
        manager.stop()
        return True

    def self_test() -> Any:
        manager.start(entry.path, ctx=entry.ctx, ngl=entry.ngl)
        try:
            provider = OpenAICompatProvider(
                model=entry.name,
                base_url=manager.base_url,
                api_key=manager.api_key or "local",
                name="llama",
            )
            return run_tool_call_self_test(provider)
        finally:
            manager.stop()

    def report(message: str) -> None:
        output.write(f"[tune] {message}\n")
        output.flush()

    result = tune_model(
        entry,
        registry=registry,
        probe=probe,
        vram_mb=vram_mb,
        self_test=self_test,
        on_status=report,
    )
    for warning in manager.warnings:
        output.write(f"[tune] WARNING: {warning}\n")
    output.write(
        f"[tune] Done in {result.attempts} attempt(s): ngl={result.settings.ngl} "
        f"ctx={result.settings.ctx} tool_call_ok={result.tool_call_ok or 'untested'}.\n"
    )
    output.flush()
    return 0


def handle_model_cli(
    command_args: list[str],
    config: Any,
    workspace_root: Path,
    *,
    output: TextIO | None = None,
    input_fn: Callable[[str], str] | None = None,
    hf_token: str = "",
    client: httpx.Client | None = None,
    resolver: Resolver | None = None,
    progress: Callable[[int, int], None] | None = None,
) -> int:
    """Dispatch `butter model <command>` and return the process exit code."""
    out = output if output is not None else sys.stdout
    read_input = input_fn if input_fn is not None else input
    if not command_args or command_args[0].lower() in ("help", "-h", "--help"):
        out.write(MODEL_USAGE + "\n")
        out.flush()
        return 0 if command_args else 2

    command = command_args[0].lower()
    rest = command_args[1:]
    try:
        registry = _model_registry(config.llama_models_dir)
        if command == "list":
            out.write(format_model_table(registry.entries()) + "\n")
            out.write(f"Models folder: {registry.models_dir.as_posix()}\n")
            out.flush()
            return 0
        if command == "info":
            if not rest:
                out.write("Usage: butter model info <name>\n")
                out.flush()
                return 2
            entry = registry.get(rest[0])
            if entry is None:
                raise ModelError(f"No registered model named '{rest[0]}'.")
            for key, value in entry.to_dict().items():
                out.write(f"{key:<14} {value}\n")
            out.write(f"{'file_present':<14} {entry.exists()}\n")
            out.flush()
            return 0
        if command == "rm":
            if not rest:
                out.write("Usage: butter model rm <name>\n")
                out.flush()
                return 2
            entry = registry.get(rest[0])
            if entry is None:
                raise ModelError(f"No registered model named '{rest[0]}'.")
            freed = 0
            removed_file = False
            target = Path(entry.path)
            try:
                inside = target.resolve().is_relative_to(registry.models_dir.resolve())
            except OSError:
                inside = False
            if inside and target.is_file():
                freed = target.stat().st_size
                target.unlink()
                removed_file = True
            registry.remove(entry.name)
            note = f"deleted the GGUF file and freed {freed / 1e9:.2f} GB" if removed_file else (
                "left the GGUF file in place (outside the models folder)"
            )
            out.write(f"[model] Removed '{entry.name}': {note}.\n")
            out.flush()
            return 0
        if command == "scan":
            added = registry.scan()
            if added:
                for entry in added:
                    out.write(f"[model] Added '{entry.name}' ({entry.size_bytes / 1e9:.2f} GB).\n")
            else:
                out.write("[model] No new GGUF files found.\n")
            out.flush()
            return 0
        if command == "suggest":
            vram_mb, source = detect_vram_mb(config.llama_vram_mb)
            out.write(f"[model] VRAM {vram_mb} MB (source: {source}).\n")
            for item in suggest_models(vram_mb):
                label = f"{item.get('repo', '')}:{item.get('quant', '')}"
                out.write(
                    f"  {item.get('name', '?'):<24} {label}  "
                    f"~{item.get('size_gb', '?')} GB  {item.get('notes', '')}\n"
                )
            out.flush()
            return 0
        if command == "pull":
            if not rest:
                out.write("Usage: butter model pull <repo[:quant]|https://...gguf>\n")
                out.flush()
                return 2
            _pull_model(
                rest[0],
                registry=registry,
                config_offline=bool(config.offline),
                config_no_web=bool(getattr(config, "no_web", False)),
                output=out,
                input_fn=read_input,
                hf_token=hf_token,
                client=client,
                resolver=resolver,
                progress=progress,
            )
            return 0
        if command == "tune":
            if not rest:
                out.write("Usage: butter model tune <name>\n")
                out.flush()
                return 2
            entry = resolve_local_model(rest[0], registry)
            return _tune_registered_model(
                entry,
                registry=registry,
                config=config,
                workspace_root=workspace_root,
                output=out,
            )
        out.write(f"Unknown model command '{command_args[0]}'.\n{MODEL_USAGE}\n")
        out.flush()
        return 2
    except LlamaServerMissing as exc:
        out.write(f"Error: {exc}\n")
        out.flush()
        return 2
    except LlamaServerError as exc:
        out.write(f"Error: {exc}\n")
        out.flush()
        return 1
    except (DiskSpaceError, ChecksumError, GGUFSanityError, DownloadError) as exc:
        out.write(f"Error: {exc}\n")
        out.flush()
        return 2 if "offline" in str(exc).lower() else 1
    except ModelError as exc:
        out.write(f"Error: {exc}\n")
        out.flush()
        return 2 if "--offline" in str(exc) else 1


def _start_llama_runtime(config: Any, workspace_root: Path) -> LlamaServerManager:
    """Resolve the registered model and start (or attach) `llama-server`."""
    registry = _model_registry(config.llama_models_dir)
    entry = resolve_local_model(config.model, registry)
    if entry.tool_call_ok == "no":
        # A failed 7.14 self-test is remembered in the registry; keep the preset
        # unreliable on later runs so the text-parser path stays active.
        from butter.providers.presets import apply_tool_calling_override

        apply_tool_calling_override(
            lookup_preset(entry.name, "llama").name, "unreliable"
        )
    if config.offline and config.llama_attach:
        from urllib.parse import urlsplit

        host = (urlsplit(str(config.llama_attach)).hostname or "").lower()
        if host and host not in ("127.0.0.1", "::1", "localhost"):
            raise LlamaServerError(
                f"Offline mode: attach URL host '{host}' is not local. "
                "Use 127.0.0.1 or remove --offline."
            )
    settings = LlamaSettings(
        binary=config.llama_binary,
        attach=config.llama_attach,
        ctx=entry.ctx or 8192,
        ngl=entry.ngl,
    )
    manager = LlamaServerManager(workspace_root=workspace_root, settings=settings)
    manager.start(
        entry.path,
        ctx=settings.ctx,
        ngl=settings.ngl,
        on_status=lambda message: print(f"[llama] {message}"),
    )
    for warning in manager.warnings:
        print(f"[llama] WARNING: {warning}")
    if manager.attach_mode:
        print(f"[llama] Attached to existing llama-server at {manager.base_url}")
    else:
        print(
            f"[llama] llama-server ready at {manager.base_url} "
            f"(port {manager.port}, pid {manager.pid})"
        )
    registry.mark_used(entry.name)
    return manager


MEMORY_CLI_USAGE = (
    "Usage: butter memory export --continue [--out PATH]\n"
    "Writes stable facts (tag 'stable' or hits >= 3) to "
    ".continue/rules/butter-memory.md. Private facts are never exported."
)


def handle_memory_cli(
    command_args: list[str],
    workspace_root: Path,
    *,
    output: TextIO | None = None,
    out_path: str | None = None,
    max_tokens: int = MAX_EXPORT_TOKENS,
) -> int:
    """Dispatch `butter memory <command>` and return the process exit code."""
    out = output if output is not None else sys.stdout
    if not command_args or command_args[0].lower() in ("help", "-h", "--help"):
        out.write(MEMORY_CLI_USAGE + "\n")
        out.flush()
        return 0 if command_args else 2
    command = command_args[0].lower()
    rest = command_args[1:]
    if command != "export":
        out.write(MEMORY_CLI_USAGE + "\n")
        out.flush()
        return 2
    if "--continue" not in rest:
        out.write("Usage: butter memory export --continue\n")
        out.flush()
        return 2
    target = out_path
    if target is None and "--out" in rest:
        index = rest.index("--out")
        if index + 1 < len(rest):
            target = rest[index + 1]
    store = MarkdownMemoryStore(workspace_root)
    result = export_continue_rules(
        store,
        workspace_root,
        max_tokens=max_tokens,
        output_path=target,
    )
    out.write(
        f"[memory] Wrote {result.fact_count} stable fact(s) to "
        f"{result.path.as_posix()} ({result.tokens} tok).\n"
    )
    if result.skipped_private:
        out.write(f"[memory] Skipped {result.skipped_private} private fact(s).\n")
    if result.skipped_cap:
        out.write(
            f"[memory] {result.skipped_cap} fact(s) left out: "
            f"export cap {max_tokens} tok.\n"
        )
    out.flush()
    return 0


def main(argv: list[str] | None = None) -> int:
    """Main CLI entry point."""
    t_start = time.perf_counter()
    parser = create_parser()
    args = parser.parse_args(argv)
    server: LlamaServerManager | None = None

    ws_path = Path(args.workspace).resolve() if args.workspace else None
    log_ws = ws_path or Path.cwd().resolve()
    if args.task == "reindex":
        from butter.memory import MarkdownMemoryStore, MemoryIndex

        mem_store = MarkdownMemoryStore(log_ws)
        mem_index = MemoryIndex(mem_store)
        stats = mem_index.reindex(rebuild=bool(args.rebuild))
        for notice in mem_index.notices:
            print(f"[memory] {notice}")
        print(
            f"Reindexed {stats.total} fact(s) "
            f"(indexed={stats.indexed}, removed={stats.removed}, unchanged={stats.unchanged})."
        )
        usage_events = UsageLedger().rebuild()
        print(f"Rebuilt usage index ({usage_events} event(s)).")
        return 0
    try:
        flags: dict[str, Any] = {}
        if args.provider is not None:
            flags["provider"] = args.provider
        if args.model is not None:
            flags["model"] = args.model
        if args.mode is not None:
            flags["mode"] = args.mode
        if args.offline is not None:
            flags["offline"] = args.offline
        if args.no_web is not None:
            flags["no_web"] = args.no_web
        if args.ollama_url is not None:
            flags["ollama_url"] = args.ollama_url
        if args.memory_inject is not None:
            flags["memory_inject"] = args.memory_inject
        if args.attach is not None:
            flags["llama_attach"] = args.attach
        if args.models_dir is not None:
            flags["llama_models_dir"] = args.models_dir
        try:
            loaded_cfg = load_config(workspace_root=ws_path, flags=flags)
        except (
            tomllib.TOMLDecodeError,
            json.JSONDecodeError,
            ValueError,
            OSError,
            UnicodeDecodeError,
        ) as exc:
            msg = format_user_error(
                exc, kind="invalid_config", context="config", workspace_root=ws_path
            )
            print(f"Error: {msg}", file=sys.stderr)
            log_path = _log_cli_error(log_ws, exc, "invalid_config", verbose=args.verbose)
            if log_path is not None:
                print(f"Log: {log_path}", file=sys.stderr)
            return 2

        if args.task == "memory":
            memory_args = list(args.extra)
            if args.continue_export and "--continue" not in memory_args:
                memory_args.append("--continue")
            return handle_memory_cli(memory_args, log_ws, out_path=args.out)

        if args.task == "usage":
            ledger = UsageLedger(
                pricing=loaded_cfg.config.pricing,
                weekly_token_budget=loaded_cfg.config.usage_weekly_token_budget,
                daily_usd_cap=loaded_cfg.config.usage_daily_usd_cap,
            )
            week = bool(args.week or "--week" in args.extra)
            by_stage = bool(args.by_stage or "--by-stage" in args.extra)
            if args.csv or "--csv" in args.extra:
                out_path = str(args.out or "")
                if not out_path and "--out" in args.extra:
                    index = args.extra.index("--out")
                    if index + 1 < len(args.extra):
                        out_path = str(args.extra[index + 1])
                if by_stage:
                    from butter.usage.stages import export_stage_csv

                    events = ledger.query_events(days=7 if week else None)
                    if out_path:
                        with open(out_path, "w", encoding="utf-8", newline="") as fh:
                            rows = export_stage_csv(events, fh)
                        print(f"Wrote {rows} usage event(s) to {out_path}")
                    else:
                        export_stage_csv(events, sys.stdout)
                elif out_path:
                    with open(out_path, "w", encoding="utf-8", newline="") as fh:
                        rows = ledger.export_csv(fh, days=7 if week else None)
                    print(f"Wrote {rows} usage event(s) to {out_path}")
                else:
                    ledger.export_csv(sys.stdout, days=7 if week else None)
                return 0
            if by_stage:
                from butter.usage.stages import (
                    aggregate_by_stage,
                    aggregate_by_template_version,
                    format_stage_usage_report,
                )

                today_events = ledger.query_events(days=1)
                week_events = ledger.query_events(days=7)
                print(
                    format_stage_usage_report(
                        aggregate_by_stage(today_events),
                        aggregate_by_stage(week_events),
                        aggregate_by_template_version(week_events),
                    )
                )
            elif week:
                print(
                    format_usage_report(
                        ledger.report(days=7), title="Usage — rolling 7 days"
                    )
                )
            else:
                print(
                    format_usage_report(
                        ledger.report(days=1), title="Usage — today"
                    )
                )
                weekly = ledger.report(days=7)
                print(
                    "Last 7 days: "
                    f"{weekly.calls} calls · {weekly.tokens:,} tok · "
                    f"${weekly.cost_usd:.4f}"
                )
            print(format_budget_status(ledger.budget()))
            return 0

        if args.task == "search":
            from butter.web.setup import (
                managed_searxng_status,
                searxng_doctor,
                searxng_setup_instructions,
                start_managed_searxng,
                stop_managed_searxng,
                test_searxng_instance,
                write_searxng_config,
            )

            extra = [str(x) for x in args.extra]
            sub = extra[0].lower() if extra else "setup"
            if sub == "start":
                ok, msg = start_managed_searxng()
                print(msg)
                return 0 if ok else 1
            if sub == "stop":
                ok, msg = stop_managed_searxng()
                print(msg)
                return 0 if ok else 1
            if sub == "status":
                st = managed_searxng_status()
                print(
                    f"SearXNG: {st['status']} | Docker: {st['docker_available']} | "
                    f"Config: {st['config_path']}"
                )
                return 0
            if sub == "doctor":
                url = getattr(loaded_cfg.config, "searxng_url", "") or "http://127.0.0.1:8888"
                print(searxng_doctor(url=url))
                return 0
            if sub == "test":
                url = (
                    getattr(loaded_cfg.config, "searxng_url", "")
                    or "http://127.0.0.1:8888"
                )
                ok, msg, _ = test_searxng_instance(url)
                print(msg)
                return 0 if ok else 1
            write_dir = args.write_config
            if not write_dir and "--write-config" in extra:
                idx = extra.index("--write-config")
                write_dir = extra[idx + 1] if idx + 1 < len(extra) else "./searxng-config"
            if write_dir:
                written = write_searxng_config(Path(write_dir))
                print(f"Wrote SearXNG settings.yml to {written}")
                return 0
            print(searxng_setup_instructions())
            return 0

        if args.task == "mcp":
            from butter.mcp.presets import (
                add_mcp_preset,
                list_mcp_servers_summary,
                remove_mcp_server,
            )

            extra = [str(x) for x in args.extra]
            sub = extra[0].lower() if extra else "list"
            if sub == "add":
                if len(extra) < 2:
                    print("Usage: butter mcp add <searxng|fetch|filesystem>", file=sys.stderr)
                    return 2
                from butter.mcp.presets import MCP_PRESETS

                preset_key = extra[1].strip().lower()
                preset_cfg = MCP_PRESETS.get(preset_key)
                if preset_cfg is not None:
                    cmd_preview = (
                        f"{preset_cfg['command']} {' '.join(preset_cfg.get('args', ()))}"
                    ).strip()
                    print(f"Will write .butter/mcp.toml to run: {cmd_preview}")
                    if "--yes" not in extra and "-y" not in extra:
                        ans = input("Confirm adding this MCP server? [y/N]: ").strip().lower()
                        if ans not in ("y", "yes"):
                            print("Cancelled.")
                            return 0
                try:
                    added = add_mcp_preset(log_ws, extra[1])
                    print(f"Added MCP preset '{added['name']}' to {added['path']}")
                    return 0
                except ValueError as exc:
                    print(f"Error: {exc}", file=sys.stderr)
                    return 2
            if sub == "remove":
                if len(extra) < 2:
                    print("Usage: butter mcp remove <name>", file=sys.stderr)
                    return 2
                ok = remove_mcp_server(log_ws, extra[1])
                print(f"Removed '{extra[1]}'." if ok else f"Server '{extra[1]}' not found.")
                return 0 if ok else 1
            items = list_mcp_servers_summary(log_ws)
            if not items:
                print("No MCP servers configured in .butter/mcp.toml.")
                return 0
            for item in items:
                print(f"  - {item['name']}: {item['command']} {' '.join(item['args'])}")
            return 0

        if args.task == "planner":
            planner = planner_runtime_from_config(
                ws_path or Path.cwd(),
                loaded_cfg.config,
                offline=bool(args.offline or args.no_web),
            )
            ok = handle_planner_command(
                planner,
                " ".join(str(x) for x in args.extra),
            )
            return 0 if ok else 1

        if args.task == "model":
            return handle_model_cli(
                list(args.extra),
                loaded_cfg.config,
                log_ws,
                hf_token=os.environ.get("HF_TOKEN", ""),
            )

        if args.task == "doctor":
            extra = [str(x).lower() for x in args.extra]
            if extra and extra[0] == "context":
                from butter.agent.budget import compute_context_budget, format_context_table
                from butter.providers.base import Capabilities, ChatResponse, Provider

                class _OfflineProbe(Provider):
                    name = loaded_cfg.config.provider
                    model = loaded_cfg.config.model

                    def capabilities(self) -> Capabilities:
                        return Capabilities(
                            tool_calling="native", streaming=True, max_context=8192
                        )

                    def list_models(self) -> list[str]:
                        return [self.model]

                    def chat(self, *a: Any, **kw: Any) -> ChatResponse:
                        return ChatResponse(message=Message(role="assistant", content=""))

                ctx_agent = build_agent(
                    model=loaded_cfg.config.model,
                    workspace_path=log_ws,
                    provider=_OfflineProbe(),
                    provider_name=loaded_cfg.config.provider,
                    offline=False,
                    no_web=bool(loaded_cfg.config.no_web),
                )
                rep = compute_context_budget(
                    ctx_agent, window_tokens=ctx_agent.config.context_window_tokens
                )
                print(format_context_table(rep))
                return 0
            report, text = run_doctor(
                log_ws, loaded_cfg.config, quick=args.quick
            )
            print(text)
            return doctor_exit_code(report)

        if args.task == "auth":
            from butter.providers.keys import list_auth_statuses

            extra = [str(x).lower() for x in args.extra]
            sub = extra[0] if extra else "list"
            if sub != "list":
                print("Usage: butter auth list", file=sys.stderr)
                return 2
            print("Butter Auth Status (no Butter account or login required):")
            for row in list_auth_statuses():
                print(
                    f"  {row['provider']:<12} {row['kind']:<10} "
                    f"{row['status']:<16} ({row['source']})"
                )
            return 0

        if loaded_cfg.config.offline and loaded_cfg.config.planner_mode != "off":
            print(
                "Offline mode: planner mode "
                f"'{loaded_cfg.config.planner_mode}' is refused. "
                "Set [planner] mode = 'off' or remove --offline.",
                file=sys.stderr,
            )
            return 2

        provider_name = loaded_cfg.config.provider
        if loaded_cfg.config.offline and provider_name.strip().lower() not in (
            "ollama",
            "llama",
        ):
            print(
                f"Offline mode: provider '{provider_name}' is non-local and is refused. "
                "Use the local 'ollama' provider or remove --offline.",
                file=sys.stderr,
            )
            return 2
        if loaded_cfg.config.offline:
            local_url_host = _url_host(loaded_cfg.config.ollama_url)
            if local_url_host not in {"localhost", "127.0.0.1", "::1"}:
                shown_host = local_url_host or loaded_cfg.config.ollama_url
                print(
                    f"Offline mode: Ollama URL host '{shown_host}' is non-local and is "
                    "refused. Use localhost, 127.0.0.1, or ::1, or remove --offline.",
                    file=sys.stderr,
                )
                return 2
        if loaded_cfg.sources.get("model") == "default":
            provider_default_model = default_model(provider_name)
            if provider_default_model:
                loaded_cfg.config.model = provider_default_model
                loaded_cfg.sources["model"] = (
                    f"provider default ({provider_name.strip().lower()})"
                )
        t_cfg_done = time.perf_counter()
        llama_base_url: str | None = args.base_url
        llama_api_key: str | None = None
        if (
            provider_name.strip().lower() == "ollama"
            and args.base_url is None
            and not os.environ.get("BUTTER_NO_AUTOSTART")
        ):
            from butter.providers.runtime_autostart import ensure_local_runtime

            rt = ensure_local_runtime(
                loaded_cfg.config.ollama_url,
                log_ws,
                models_dir=(
                    Path(loaded_cfg.config.llama_models_dir)
                    if loaded_cfg.config.llama_models_dir
                    else None
                ),
            )
            if rt.started_ollama and rt.message:
                print(f"[runtime] {rt.message}")
            elif rt.backend == "llama-server" and rt.llama_manager is not None:
                server = rt.llama_manager
                provider_name = "llama"
                llama_base_url = rt.base_url
                llama_api_key = server.api_key or None
                print(f"[runtime] {rt.message}")
        if provider_name.strip().lower() == "llama" and args.base_url is None and server is None:
            try:
                server = _start_llama_runtime(loaded_cfg.config, log_ws)
            except LlamaServerMissing as exc:
                print(f"Error: {exc}", file=sys.stderr)
                return 2
            except LlamaServerError as exc:
                print(f"Error: {exc}", file=sys.stderr)
                return 1
            llama_base_url = server.base_url
            llama_api_key = server.api_key or None
        usage_ledger = UsageLedger(
            pricing=loaded_cfg.config.pricing,
            weekly_token_budget=loaded_cfg.config.usage_weekly_token_budget,
            daily_usd_cap=loaded_cfg.config.usage_daily_usd_cap,
        )
        rules_loader = RulesLoader(workspace_root=ws_path)
        t_key = loaded_cfg.config.tavily_api_key or (
            resolve_api_key("tavily").api_key or ""
        )
        e_key = loaded_cfg.config.exa_api_key or (
            resolve_api_key("exa").api_key or ""
        )
        s_backend = loaded_cfg.config.search_backend
        if not s_backend:
            if t_key:
                s_backend = "tavily"
            elif e_key:
                s_backend = "exa"
        try:
            agent = build_agent(
                model=loaded_cfg.config.model,
                workspace_path=ws_path,
                mode=loaded_cfg.config.mode,  # type: ignore[arg-type]
                rules_loader=rules_loader,
                provider_name=provider_name,
                base_url=llama_base_url,
                api_key=llama_api_key,
                offline=loaded_cfg.config.offline,
                no_web=loaded_cfg.config.no_web,
                ollama_url=loaded_cfg.config.ollama_url,
                search_backend=s_backend,
                tavily_api_key=t_key,
                exa_api_key=e_key,
                memory_inject=loaded_cfg.config.memory_inject,
                memory_max_inject=loaded_cfg.config.memory_max_inject,
                memory_floor=loaded_cfg.config.memory_floor,
                memory_soft_cap=loaded_cfg.config.memory_soft_cap,
                edit_fuzzy_threshold=loaded_cfg.config.edit_fuzzy_threshold,
                health_ladder=loaded_cfg.config.health_ladder,
                server=server,
                config_snapshot=loaded_cfg.config,
                usage_ledger=usage_ledger,
            )
        except ProviderError as exc:
            kind = classify(exc)
            print(
                f"Error: {format_user_error(exc, kind=kind, workspace_root=ws_path)}",
                file=sys.stderr,
            )
            log_path = _log_cli_error(log_ws, exc, kind, verbose=args.verbose)
            if log_path is not None:
                print(f"Log: {log_path}", file=sys.stderr)
            return get_exit_code(exc, kind=kind)

        _editor_summary, _editor_warning = apply_editor_context(
            rules_loader, agent.workspace_root
        )
        if _editor_warning:
            print(f"[editor] {_editor_warning}", file=sys.stderr)

        t_agent_done = time.perf_counter()
        if args.resume is not None and args.new:
            print(
                "Error: --resume and --new cannot be used together. "
                "Use --resume to continue a session or --new to start one.",
                file=sys.stderr,
            )
            return 2

        def _emit_profile() -> None:
            if args.profile:
                t_end = time.perf_counter()
                cfg_ms = (t_cfg_done - t_start) * 1000.0
                agent_ms = (t_agent_done - t_cfg_done) * 1000.0
                run_ms = (t_end - t_agent_done) * 1000.0
                total_ms = (t_end - t_start) * 1000.0
                print(
                    f"[profile] config={cfg_ms:.1f}ms | build_agent={agent_ms:.1f}ms "
                    f"| run={run_ms:.1f}ms | total={total_ms:.1f}ms",
                    file=sys.stderr,
                )

        editor_context = ""
        if args.file or args.selection:
            try:
                editor_context = load_editor_context(
                    agent.workspace_root, args.file, args.selection
                )
            except ValueError as exc:
                print(f"Error: {exc}", file=sys.stderr)
                return 2

        if getattr(args, "attach_files", None):
            from butter.attachments.extractors import extract_attachment
            from butter.attachments.fit import fit_attachments_to_context
            from butter.attachments.store import AttachmentStore

            att_store = AttachmentStore(agent.workspace_root)
            audit = getattr(agent, "audit_logger", None)
            metas = []
            for raw_p in args.attach_files:
                try:
                    att = att_store.add_file(raw_p, source="cli", audit_logger=audit)
                    ready = extract_attachment(att_store, att.id)
                    metas.append(ready)
                except Exception as exc:
                    print(f"Error attaching '{raw_p}': {exc}", file=sys.stderr)
                    return 2
            if metas:
                win = int(getattr(agent.config, "context_window_tokens", 8192) or 8192)
                fit = fit_attachments_to_context(
                    att_store,
                    metas,
                    window_tokens=win,
                    fixed_overhead_tokens=min(2000, int(win * 0.2)),
                    output_reserve_tokens=round(win * 0.15),
                    query=str(args.task or ""),
                )
                att_ctx = "\n\n".join(p for p in (fit.pinned_summary, fit.content) if p)
                editor_context = (
                    f"{att_ctx}\n\n{editor_context}".strip() if editor_context else att_ctx
                )

        if args.task == "serve":
            from butter.providers.discovery import (
                discover_all_models,
                list_ollama_models,
            )
            from butter.roles import RoleSettings, map_interaction_to_permission_mode
            from butter.serve import ServeState, create_serve_server

            serve_store = SessionStore(workspace=agent.workspace_root)
            serve_session_id = serve_store.create_session_id()
            serve_live = LiveSession(
                serve_store,
                serve_session_id,
                provider=str(getattr(agent.provider, "name", provider_name)),
                model=str(getattr(agent.provider, "model", None) or loaded_cfg.config.model),
            )
            agent.on_message = serve_live.persist

            def _serve_new_session() -> None:
                nonlocal serve_live, serve_session_id
                serve_session_id = serve_store.create_session_id()
                agent.messages = []
                serve_live = LiveSession(
                    serve_store,
                    serve_session_id,
                    provider=str(getattr(agent.provider, "name", provider_name)),
                    model=str(getattr(agent.provider, "model", None) or loaded_cfg.config.model),
                )
                agent.on_message = serve_live.persist

            role_settings = RoleSettings()
            work_mode = "chat"
            perm_level = "ask"

            def _sync_serve_policy() -> None:
                if isinstance(agent.executor.policy, PermissionEngine):
                    if perm_level in ("auto", "full"):
                        agent.executor.policy.mode = "trusted"
                    elif perm_level == "locked":
                        agent.executor.policy.mode = "locked"
                    else:
                        agent.executor.policy.mode = "ask"

            def _get_models() -> list[dict[str, str]]:
                from butter.providers.keys import resolve_api_key

                models_dir = Path(args.models_dir) if getattr(args, "models_dir", None) else None
                gem_key = resolve_api_key("gemini").api_key
                ds_key = resolve_api_key("deepseek").api_key
                choices = discover_all_models(
                    loaded_cfg.config.ollama_url,
                    models_dir=models_dir,
                    ollama_probe=lambda u: list_ollama_models(u, timeout_s=0.5),
                    gemini_key=gem_key,
                    deepseek_key=ds_key,
                )
                seen: set[tuple[str, str]] = set()
                out: list[dict[str, str]] = []
                active_provider = str(
                    getattr(agent.provider, "name", "")
                    or loaded_cfg.config.provider
                    or "ollama"
                ).lower()
                active_model = str(
                    getattr(agent.provider, "model", "")
                    or loaded_cfg.config.model
                    or ""
                )
                if active_model:
                    seen.add((active_provider, active_model))
                    out.append(
                        {
                            "id": active_model,
                            "provider": active_provider,
                            "source": "active",
                            "detail": "active",
                        }
                    )
                for choice in choices:
                    key = (choice.provider.lower(), choice.model)
                    if key in seen:
                        continue
                    seen.add(key)
                    out.append(
                        {
                            "id": choice.model,
                            "provider": choice.provider,
                            "source": choice.source,
                            "detail": choice.detail,
                        }
                    )
                return out

            def _get_settings() -> dict[str, Any]:
                from butter.providers.keys import list_auth_statuses

                data = role_settings.to_dict()
                data["mode"] = work_mode
                data["permission"] = perm_level
                data["context_window_tokens"] = int(agent.config.context_window_tokens)
                data["keys"] = list_auth_statuses()
                return data

            def _update_settings(patch: dict[str, Any]) -> dict[str, Any]:
                nonlocal work_mode, perm_level
                sub_patch = {k: v for k, v in patch.items() if k in ("roles", "planner")}
                if sub_patch:
                    role_settings.apply_patch(sub_patch)
                if "context_window_tokens" in patch:
                    try:
                        win_val = int(patch["context_window_tokens"])
                        if 1024 <= win_val <= 2_000_000:
                            agent.config.context_window_tokens = win_val
                    except (TypeError, ValueError):
                        pass
                if "mode" in patch:
                    raw_mode = str(patch["mode"]).strip().lower()
                    from butter.roles import load_custom_modes

                    custom_ids = {m.id for m in load_custom_modes(agent.workspace_root)}
                    if raw_mode in ("chat", "plan", "research") or raw_mode in custom_ids:
                        work_mode = raw_mode
                        _sync_serve_policy()
                    elif raw_mode in ("ask", "act"):
                        role_settings.apply_patch({"mode": raw_mode})
                        if isinstance(agent.executor.policy, PermissionEngine):
                            agent.executor.policy.mode = map_interaction_to_permission_mode(
                                raw_mode
                            )
                if "permission" in patch:
                    raw_perm = str(patch["permission"]).strip().lower()
                    if raw_perm in ("ask", "auto", "full", "locked"):
                        perm_level = raw_perm
                        _sync_serve_policy()
                return _get_settings()

            def _auto_approve(req: Any) -> bool:
                return perm_level in ("auto", "full") and req.risk.value in ("write", "exec")

            def _run_serve_command(cmd: str) -> dict[str, Any]:
                from io import StringIO

                from butter.tools.backups import BackupStore

                c = cmd.strip().lower()
                buf = StringIO()
                prev_out = sys.stdout
                sys.stdout = buf
                try:
                    if c == "undo":
                        bstore = BackupStore(agent.workspace_root / ".butter" / "backups")
                        handle_undo_command(bstore, input_fn=lambda _p: "y")
                    elif c == "compact":
                        res_c = compact_messages(
                            agent, window_tokens=agent.config.context_window_tokens, force=True
                        )
                        if res_c.compacted:
                            print(f"[context] {res_c.notice} ({res_c.method})")
                        else:
                            print("[context] Nothing to compact yet.")
                    elif c == "context":
                        handle_context_command(
                            agent, window_tokens=agent.config.context_window_tokens
                        )
                    elif c == "doctor":
                        handle_doctor_command(agent)
                    else:
                        return {"ok": False, "message": f"Unknown command: {cmd}"}
                finally:
                    sys.stdout = prev_out
                msg = buf.getvalue().strip() or f"Ran {c}."
                agent.event_bus.emit(ContextNotice(message=msg))
                return {"ok": True, "message": msg}

            def _serve_run_task(prompt: str, cancel_ev: threading.Event) -> None:
                from butter.ui.events import ToolFinished
                from butter.ui.fullscreen import AutoReviewNeeded

                changed_in_turn: list[str] = []

                def _collect_chg(ev: Any) -> None:
                    if isinstance(ev, ToolFinished) and ev.result.changed_files:
                        for fp in ev.result.changed_files:
                            if fp not in changed_in_turn:
                                changed_in_turn.append(fp)

                unsub_chg = agent.event_bus.subscribe(_collect_chg)
                try:
                    _serve_run_task_inner(prompt, cancel_ev)
                    if perm_level == "auto" and changed_in_turn and not cancel_ev.is_set():
                        agent.event_bus.emit(
                            AutoReviewNeeded(files=tuple(changed_in_turn), task_id="")
                        )
                finally:
                    unsub_chg()

            def _serve_run_custom_mode(
                mode: Any, prompt: str, cancel_ev: threading.Event
            ) -> None:
                import re
                import time

                from butter.core import Message
                from butter.permissions import WorkspaceGuard, is_sensitive_path
                from butter.planner.consent import has_consent
                from butter.search_backend import create_search_backend
                from butter.ui.events import (
                    ProviderCallFinished,
                    ProviderCallStarted,
                    TaskFinished,
                )
                from butter.ui.fullscreen import PlanUpdated

                orig_provider = agent.provider
                run_id = time.strftime("%Y%m%d_%H%M%S")
                run_dir = agent.workspace_root / ".butter" / "runs" / run_id
                run_dir.mkdir(parents=True, exist_ok=True)
                guard = WorkspaceGuard(agent.workspace_root)

                researcher_ep = getattr(mode, "researcher", None)
                search_backend = str(
                    getattr(mode, "search_backend", "none") or "none"
                ).strip().lower()
                role_eps = [mode.planner, mode.worker, mode.reviewer]
                if researcher_ep is not None:
                    role_eps.append(researcher_ep)

                if mode.has_cloud:
                    for ep in role_eps:
                        is_cloud = ep.provider in ("gemini", "deepseek", "openai")
                        if is_cloud and not has_consent(
                            agent.workspace_root, ep.provider, ep.model
                        ):
                            agent.event_bus.emit(
                                ContextNotice(
                                    message=(
                                        f"[consent] Cloud provider '{ep.provider}' used by "
                                        f"'{mode.label}'. Grant consent in CLI or switch to local."
                                    )
                                )
                            )

                def _switch_role(ep: Any) -> None:
                    cur_p = str(getattr(agent.provider, "name", "")).lower()
                    cur_m = str(getattr(agent.provider, "model", ""))
                    if cur_p == ep.provider.lower() and cur_m == ep.model:
                        return
                    agent.provider = build_provider(ep.provider, model=ep.model)

                try:
                    agent.event_bus.emit(
                        ProviderCallStarted(
                            label=f"Planner ({mode.planner.provider}:{mode.planner.model})"
                        )
                    )
                    plan_json: dict[str, Any] = {}
                    try:
                        _switch_role(mode.planner)
                        schema_hint = (
                            "Return ONLY valid JSON matching:\n"
                            '{"goal": "...", "steps": [{"id": 1, "file": "path/to/file.py", '
                            '"action": "create|edit|run", "changes": "...", '
                            '"signatures": ["def ..."], "edge_cases": ["..."], '
                            '"verify": "python -m pytest -q", "depends_on": []}]}\n'
                            f"Max {mode.max_steps} steps. One file per step. Task: {prompt}"
                        )
                        for _attempt in range(2):
                            if cancel_ev.is_set():
                                break
                            resp = agent.provider.chat(
                                messages=[Message(role="user", content=schema_hint)],
                                tools=None,
                                cancel=cancel_ev,
                            )
                            raw_txt = (resp.message.content or "").strip()
                            if raw_txt.startswith("```"):
                                raw_txt = raw_txt.strip("`").lstrip("json").strip()
                            m_json = re.search(r"\{[\s\S]*\}", raw_txt)
                            cand = m_json.group(0) if m_json else raw_txt
                            try:
                                parsed = json.loads(cand)
                                if isinstance(parsed, dict) and isinstance(
                                    parsed.get("steps"), list
                                ):
                                    plan_json = parsed
                                    break
                            except Exception as exc:
                                schema_hint = (
                                    f"Previous JSON failed ({exc}). Return ONLY valid JSON.\n"
                                    + schema_hint
                                )
                    except Exception as exc:
                        agent.event_bus.emit(
                            ContextNotice(
                                message=f"[planner] Failed ({exc}); falling back to direct run."
                            )
                        )
                    finally:
                        agent.event_bus.emit(ProviderCallFinished())

                    raw_steps = plan_json.get("steps") or []
                    valid_steps: list[dict[str, Any]] = []
                    for i, st in enumerate(raw_steps[: mode.max_steps], 1):
                        if not isinstance(st, dict):
                            continue
                        fpath = str(st.get("file") or "").strip()
                        if fpath:
                            try:
                                resolved = guard.resolve_inside(fpath)
                            except Exception:
                                continue
                            if is_sensitive_path(str(resolved)):
                                continue
                        valid_steps.append(
                            {
                                "id": int(st.get("id", i)),
                                "file": fpath,
                                "action": str(st.get("action") or "edit"),
                                "changes": str(st.get("changes") or ""),
                                "signatures": list(st.get("signatures") or []),
                                "edge_cases": list(st.get("edge_cases") or []),
                                "verify": str(st.get("verify") or ""),
                                "depends_on": list(st.get("depends_on") or []),
                            }
                        )
                    if not valid_steps:
                        _serve_run_task_inner_fallback(prompt, cancel_ev)
                        return

                    (run_dir / "plan.json").write_text(
                        json.dumps(
                            {"goal": plan_json.get("goal", prompt), "steps": valid_steps},
                            indent=2,
                        ),
                        encoding="utf-8",
                    )
                    labels = [
                        *[f"{s['file'] or s['action']}: {s['changes'][:60]}" for s in valid_steps],
                        "Final overview & tool summary",
                    ]
                    statuses = ["pending"] * len(labels)
                    agent.event_bus.emit(
                        ContextNotice(
                            message=(
                                f"[{mode.label}] {len(valid_steps)} steps "
                                f"(Planner: {mode.planner.model}, Worker: {mode.worker.model})"
                            )
                        )
                    )
                    agent.event_bus.emit(
                        PlanUpdated(steps=tuple(zip(statuses, labels, strict=True)))
                    )

                    research_notes = ""
                    if (
                        researcher_ep is not None
                        and search_backend != "none"
                        and not cancel_ev.is_set()
                    ):
                        agent.event_bus.emit(
                            ProviderCallStarted(
                                label=(
                                    f"Researcher ({researcher_ep.provider}:"
                                    f"{researcher_ep.model} · {search_backend})"
                                )
                            )
                        )
                        try:
                            _switch_role(researcher_ep)
                            plan_files = ", ".join(s["file"] for s in valid_steps if s["file"])
                            q_prompt = (
                                f"Task: {prompt}\n"
                                f"Plan files: {plan_files}\n"
                                "List 1 to 2 short web search queries needed "
                                "(one per line, no bullets)."
                            )
                            q_resp = agent.provider.chat(
                                messages=[Message(role="user", content=q_prompt)],
                                tools=None,
                                cancel=cancel_ev,
                            )
                            queries = [
                                q.strip("-*0123456789. ").strip()
                                for q in (q_resp.message.content or "").splitlines()
                                if q.strip()
                            ][:2]
                            cfg = getattr(agent, "config", None)
                            sb = create_search_backend(
                                search_backend,
                                tavily_api_key=str(getattr(cfg, "tavily_api_key", "") or ""),
                                exa_api_key=str(getattr(cfg, "exa_api_key", "") or ""),
                            )
                            snippets: list[str] = []
                            for q in queries:
                                if cancel_ev.is_set():
                                    break
                                for res_item in sb.search(q, max_results=2):
                                    snippets.append(
                                        f"- {res_item.title} ({res_item.url}): "
                                        f"{res_item.snippet[:180]}"
                                    )
                            if snippets:
                                research_notes = "\n".join(snippets)[:1200]
                        except Exception as exc:
                            agent.event_bus.emit(
                                ContextNotice(
                                    message=f"[researcher] Skipped ({exc})."
                                )
                            )
                        finally:
                            agent.event_bus.emit(ProviderCallFinished())

                    _switch_role(mode.worker)
                    step_records: list[dict[str, Any]] = []
                    total_tools = 0
                    mode_tool_logs: list[str] = []

                    def _mode_log_tool(ev: Any) -> None:
                        from butter.ui.events import ToolFinished

                        if isinstance(ev, ToolFinished):
                            st_tag = "ok" if ev.result.ok else "failed"
                            first_ln = (
                                str(ev.result.output or "").strip().splitlines()
                                or ["(no output)"]
                            )[0][:140]
                            mode_tool_logs.append(f"- `{ev.call.name}` ({st_tag}): {first_ln}")

                    unsub_mtl = agent.event_bus.subscribe(_mode_log_tool)
                    try:
                        for idx, st in enumerate(valid_steps):
                            if cancel_ev.is_set():
                                break
                            statuses[idx] = "active"
                            agent.event_bus.emit(
                                PlanUpdated(steps=tuple(zip(statuses, labels, strict=True)))
                            )
                            res_ctx = (
                                f"\nResearch notes:\n{research_notes}\n"
                                if research_notes
                                else ""
                            )
                            w_prompt = (
                                f"Step {idx + 1}/{len(valid_steps)} for '{st['file']}': "
                                f"{st['changes']}\n"
                                f"Signatures: {st['signatures']}\n"
                                f"Edge cases: {st['edge_cases']}\n"
                                f"Verify command: {st['verify']}\n"
                                f"{res_ctx}"
                                "Work ONLY on this step/file using workspace tools directly."
                            )
                            step_res = agent.run(w_prompt, cancel_event=cancel_ev)
                            total_tools += int(getattr(step_res, "tool_calls_count", 0) or 0)
                            reason = str(getattr(step_res, "reason", "done") or "done")
                            statuses[idx] = (
                                "done" if reason in ("done", "completed", "ok") else "failed"
                            )
                            step_records.append(
                                {"step": st, "status": statuses[idx], "reason": reason}
                            )
                            agent.event_bus.emit(
                                PlanUpdated(steps=tuple(zip(statuses, labels, strict=True)))
                            )
                    finally:
                        unsub_mtl()

                    statuses[-1] = "active"
                    agent.event_bus.emit(
                        PlanUpdated(steps=tuple(zip(statuses, labels, strict=True)))
                    )
                    agent.event_bus.emit(
                        ProviderCallStarted(
                            label=f"Reviewer ({mode.reviewer.provider}:{mode.reviewer.model})"
                        )
                    )
                    tools_md = (
                        "\n".join(mode_tool_logs[:25])
                        if mode_tool_logs
                        else "- (no tool calls)"
                    )
                    report_text = ""
                    try:
                        _switch_role(mode.reviewer)
                        rev_prompt = (
                            f"Write a concise Markdown review overview for goal: {prompt}\n"
                            f"Step records: {json.dumps(step_records)}\n"
                            f"Tools & outputs:\n{tools_md}\n"
                            "Include: Summary, Plan vs Result, Per-file Changes, Tests, "
                            "Open Issues."
                        )
                        rev_resp = agent.provider.chat(
                            messages=[Message(role="user", content=rev_prompt)],
                            tools=None,
                            cancel=cancel_ev,
                        )
                        report_text = (rev_resp.message.content or "").strip()
                    except Exception as exc:
                        report_text = (
                            f"Completed {len(step_records)} steps "
                            f"(reviewer error: {exc})."
                        )
                    finally:
                        agent.event_bus.emit(ProviderCallFinished())
                    if not report_text:
                        report_text = f"Completed {len(step_records)} steps."
                    statuses[-1] = "done"
                    agent.event_bus.emit(
                        PlanUpdated(steps=tuple(zip(statuses, labels, strict=True)))
                    )
                    (run_dir / "report.md").write_text(report_text, encoding="utf-8")
                    agent.event_bus.emit(
                        TaskFinished(
                            reason="done",
                            turns=len(labels),
                            tool_calls_count=total_tools,
                            text=report_text,
                        )
                    )
                finally:
                    agent.provider = orig_provider

            def _serve_run_task_inner_fallback(
                prompt: str, cancel_ev: threading.Event
            ) -> None:
                agent.run(prompt, cancel_event=cancel_ev)

            def _serve_run_task_inner(prompt: str, cancel_ev: threading.Event) -> None:
                from butter.roles import load_custom_modes

                custom_map = {m.id: m for m in load_custom_modes(agent.workspace_root)}
                if work_mode in custom_map:
                    _serve_run_custom_mode(custom_map[work_mode], prompt, cancel_ev)
                    return
                is_planned = work_mode == "plan"
                is_research = work_mode == "research"
                if not (is_planned or is_research):
                    agent.run(prompt, cancel_event=cancel_ev)
                    return

                import re

                from butter.agent.profiles import filter_plan_steps, needs_plan
                from butter.core import Message
                from butter.ui.events import (
                    ProviderCallFinished,
                    ProviderCallStarted,
                    TaskFinished,
                )
                from butter.ui.fullscreen import PlanUpdated

                if not is_research and not needs_plan(prompt):
                    agent.run(prompt, cancel_event=cancel_ev)
                    return

                steps: list[str] = []
                label = "research" if is_research else "plan"
                agent.event_bus.emit(
                    ProviderCallStarted(
                        label="Planning research queries" if is_research else "Creating plan steps"
                    )
                )
                try:
                    plan_prompt = (
                        "List 1 to 4 specific things to search or inspect "
                        "(format: '1. <query>', one line each, NO prose) "
                        f"to research: {prompt}"
                        if is_research
                        else (
                            "If the request is a greeting, question, or explanation that needs "
                            "NO file edits or shell commands, output ONLY: NO_PLAN_NEEDED.\n"
                            "Otherwise, output ONLY 2 to 4 short, plain-language action steps "
                            "for the CURRENT task below (format: '1. <verb> <target>'). "
                            "Never invent unrelated files. Never write shell commands like "
                            "'touch', 'echo', '&&', or raw code in step titles. No prose.\n"
                            f"Task: {prompt}"
                        )
                    )
                    plan_run_id = f"run_{int(time.time())}"
                    if agent.audit_logger is not None:
                        setattr(
                            agent.audit_logger,
                            "_trace_ctx",
                            {
                                "run_id": plan_run_id,
                                "step": 0,
                                "role": "planner",
                            },
                        )
                        if getattr(agent.provider, "name", "") == "ollama":
                            try:
                                import subprocess as _sp

                                ps_start = _sp.run(
                                    ["ollama", "ps"],
                                    capture_output=True,
                                    text=True,
                                    timeout=3,
                                    check=False,
                                ).stdout.strip()
                            except Exception as _ps_exc:
                                ps_start = f"error: {_ps_exc}"
                            agent.audit_logger.log_event(
                                "ollama_ps",
                                {
                                    "run_id": plan_run_id,
                                    "step": 0,
                                    "reason": "run_start",
                                    "output": ps_start,
                                },
                            )
                    plan_msgs = [Message(role="user", content=plan_prompt)]
                    plan_est = agent.token_estimator.estimate_messages(
                        plan_msgs,
                        tools=None,
                        model=getattr(agent.provider, "model", None) or agent.provider.name,
                    )
                    plan_t0 = time.perf_counter()
                    plan_resp = agent.provider.chat(
                        messages=plan_msgs,
                        tools=None,
                        cancel=cancel_ev,
                    )
                    plan_ms = int((time.perf_counter() - plan_t0) * 1000)
                    if agent.audit_logger is not None:
                        pm = getattr(plan_resp, "metrics", None) or {}
                        p_model = getattr(agent.provider, "model", None) or agent.provider.name
                        p_ctx = pm.get("num_ctx", getattr(agent.provider, "num_ctx", None))
                        agent.audit_logger.log_event(
                            "provider_call",
                            {
                                "run_id": plan_run_id,
                                "step": 0,
                                "role": "planner",
                                "turn": 1,
                                "model": p_model,
                                "num_ctx": p_ctx,
                                "num_messages": 1,
                                "num_tools": 0,
                                "est_prompt_tokens": plan_est,
                                "ttfb_ms": pm.get("ttfb_ms"),
                                "ttft_ms": pm.get("ttft_ms"),
                                "total_ms": pm.get("total_ms", plan_ms),
                                "load_duration": pm.get("load_duration"),
                                "prompt_eval_count": pm.get("prompt_eval_count"),
                                "prompt_eval_duration": pm.get("prompt_eval_duration"),
                                "eval_count": pm.get("eval_count"),
                                "eval_duration": pm.get("eval_duration"),
                                "total_duration": pm.get("total_duration"),
                                "done_reason": pm.get("done_reason", plan_resp.finish_reason),
                            },
                        )
                    raw_plan = (plan_resp.message.content or "").strip()
                    if "NO_PLAN_NEEDED" not in raw_plan.upper():
                        for ln in raw_plan.splitlines():
                            m = re.match(r"^\s*(?:[-*]\s*)?(?:Step\s*)?\d+[.):]\s+(.+)$", ln, re.I)
                            if m:
                                cleaned = m.group(1).strip().strip("*").rstrip(":").strip()
                                if cleaned:
                                    steps.append(cleaned)
                        steps = steps[: (4 if is_research else 5)]
                        if not is_research and steps:
                            steps = filter_plan_steps(steps)
                    if not is_research and steps:
                        from butter.agent.profiles import plan_missing_verify_step

                        if plan_missing_verify_step(prompt, steps):
                            revise_prompt = (
                                "Your plan missed running/testing/fixing. Output updated "
                                "numbered steps that include running and fixing:\n"
                                + "\n".join(f"{i+1}. {s}" for i, s in enumerate(steps))
                                + f"\nTask: {prompt}"
                            )
                            try:
                                rev_resp = agent.provider.chat(
                                    messages=[Message(role="user", content=revise_prompt)],
                                    tools=None,
                                    cancel=cancel_ev,
                                )
                                rev_steps: list[str] = []
                                for ln in (rev_resp.message.content or "").splitlines():
                                    m = re.match(
                                        r"^\s*(?:[-*]\s*)?(?:Step\s*)?\d+[.):]\s+(.+)$",
                                        ln,
                                        re.I,
                                    )
                                    if m and m.group(1).strip():
                                        rev_steps.append(m.group(1).strip().strip("*").rstrip(":").strip())
                                rev_steps = filter_plan_steps(rev_steps[:5])
                                if rev_steps:
                                    steps = rev_steps
                            except Exception:
                                pass
                            if plan_missing_verify_step(prompt, steps):
                                steps.append("Run and verify the code")
                finally:
                    agent.event_bus.emit(ProviderCallFinished())

                if not steps:
                    agent.run(prompt, cancel_event=cancel_ev)
                    return

                all_steps = [*steps, "Final overview & tool summary"]
                agent.event_bus.emit(
                    ContextNotice(message=f"[{label}] {len(all_steps)} steps queued.")
                )
                statuses = ["pending"] * len(all_steps)
                agent.event_bus.emit(
                    PlanUpdated(steps=tuple(zip(statuses, all_steps, strict=True)))
                )
                total_tools = 0
                completed_notes: list[str] = []
                serve_tool_logs: list[str] = []
                step_cmd_failed = [False]
                step_had_failure = [False]
                step_recovered = [False]
                file_write_counts: dict[str, int] = {}
                fact_files: dict[str, dict[str, Any]] = {}
                fact_commands: list[dict[str, Any]] = []
                fact_failures: list[dict[str, Any]] = []
                tool_t0: dict[str, float] = {}

                from butter.agent.profiles import (
                    PlanStateTracker,
                    build_repo_map,
                    detect_runtime_preflight,
                    extract_exports,
                    resolve_model_profile,
                )

                m_prof = resolve_model_profile(
                    str(getattr(agent.provider, "name", "ollama")),
                    str(getattr(agent.provider, "model", "")),
                    num_ctx=int(getattr(agent.config, "context_window_tokens", 8192) or 8192),
                )
                runtime_hint = detect_runtime_preflight(agent.workspace_root)
                repo_hint = build_repo_map(
                    agent.workspace_root, budget_tokens=m_prof.repo_map_budget_tokens
                )
                state_tracker = PlanStateTracker()
                last_failed_files: set[str] = set()

                def _serve_log_tool(ev: Any) -> None:
                    from butter.ui.events import ToolFinished, ToolRequested

                    if isinstance(ev, ToolRequested):
                        tool_t0[ev.call.id] = time.perf_counter()
                        return
                    if isinstance(ev, ToolFinished):
                        out_txt = str(ev.result.output or "")
                        is_cmd_fail = (
                            ev.call.name == "run_command"
                            and "Exit code:" in out_txt
                            and "Exit code: 0" not in out_txt
                        )
                        st_tag = "ok" if (ev.result.ok and not is_cmd_fail) else "failed"
                        out_lines = [
                            ln for ln in out_txt.strip().splitlines()
                            if ln.strip() and not ln.startswith("Done: Exit code:")
                        ]
                        first_ln = (out_lines or ["(no output)"])[0][:140]
                        serve_tool_logs.append(f"- `{ev.call.name}` ({st_tag}): {first_ln}")
                        if st_tag == "failed":
                            fact_failures.append({"tool": ev.call.name, "reason": first_ln})
                            step_had_failure[0] = True
                        elif step_had_failure[0] and ev.call.name in (
                            "write_file",
                            "edit_file",
                            "run_command",
                        ):
                            step_recovered[0] = True
                        if ev.result.ok:
                            bstore = state._get_baseline_store()
                            pending_map = (
                                {e["path"]: e for e in bstore.list_pending()}
                                if bstore is not None
                                else {}
                            )
                            for fp in getattr(ev.result, "changed_files", ()) or ():
                                file_write_counts[fp] = file_write_counts.get(fp, 0) + 1
                                exps = extract_exports((agent.workspace_root / fp).resolve())
                                state_tracker.record_write(
                                    fp,
                                    created=ev.call.name == "write_file",
                                    exports=exps,
                                )
                                be = pending_map.get(fp)
                                if be is not None:
                                    fact_files[fp] = {
                                        "path": fp,
                                        "kind": be.get("kind", "modified"),
                                        "added": int(be.get("added", 0)),
                                        "removed": int(be.get("removed", 0)),
                                    }
                                elif fp not in fact_files:
                                    ch_kind = (
                                        "created"
                                        if ev.call.name == "write_file"
                                        else "modified"
                                    )
                                    fact_files[fp] = {
                                        "path": fp,
                                        "kind": ch_kind,
                                        "added": 0,
                                        "removed": 0,
                                    }
                        if ev.call.name == "run_command":
                            cmd_str = str((ev.call.arguments or {}).get("command", "")).strip()
                            ec = 0 if "Exit code: 0" in out_txt else 1
                            step_cmd_failed[0] = ec != 0
                            dur_s = round(
                                time.perf_counter() - tool_t0.pop(ev.call.id, time.perf_counter()),
                                2,
                            )
                            short_cmd_out = " | ".join(
                                ln for ln in out_lines if not ln.startswith("Exit code:")
                            )[:120]
                            fact_commands.append({
                                "command": cmd_str,
                                "exit_code": ec,
                                "duration_s": dur_s,
                                "output": short_cmd_out,
                            })
                            state_tracker.record_command(cmd_str[:60], ec, first_ln if ec else "")
                            last_failed_files.clear()
                            if ec != 0:
                                for _mf in re.findall(
                                    r"[\w./-]+\.(?:py|ts|tsx|js|jsx|json|toml|md)\b", out_txt
                                ):
                                    last_failed_files.add(Path(_mf).name)

                unsub_stl = agent.event_bus.subscribe(_serve_log_tool)
                prev_skip = getattr(agent.config, "skip_post_tool_summary", False)
                agent.config.skip_post_tool_summary = getattr(
                    loaded_cfg.config, "skip_post_tool_summary", True
                )
                try:
                    for idx, step_text in enumerate(steps):
                        if cancel_ev.is_set():
                            break
                        step_cmd_failed[0] = False
                        step_had_failure[0] = False
                        step_recovered[0] = False
                        statuses[idx] = "active"
                        agent.event_bus.emit(
                            PlanUpdated(steps=tuple(zip(statuses, all_steps, strict=True)))
                        )
                        prior_ctx = (
                            "\nPrevious steps completed:\n" + "\n".join(completed_notes[-4:])
                            if completed_notes
                            else ""
                        )
                        pstate = state_tracker.render(
                            budget_tokens=m_prof.plan_state_budget_tokens
                        )
                        static_prefix = "\n".join(
                            b for b in (repo_hint, runtime_hint) if b
                        )
                        step_prompt = (
                            (f"{static_prefix}\n\n" if static_prefix else "")
                            + f"Overall goal: {prompt}\n"
                            + "Important: Do NOT ask the user for details or say you need more "
                            + "info; use tools (list_files, read_file, write_file, edit_file, "
                            + "run_command) directly to inspect files, run checks, and finish."
                            + (f"\n\n{pstate}" if pstate else "")
                            + prior_ctx
                            + f"\n\nExecute Step {idx + 1}/{len(steps)} now: {step_text}"
                        )
                        if agent.audit_logger is not None:
                            setattr(
                                agent.audit_logger,
                                "_trace_ctx",
                                {
                                    "run_id": plan_run_id,
                                    "step": idx + 1,
                                    "role": "worker",
                                },
                            )
                        mentioned_files = re.findall(
                            r"[\w./-]+\.(?:py|ts|tsx|js|jsx|json|toml|md)\b", step_text
                        )
                        prev_allowed = getattr(agent.config, "allowed_existing_write_files", None)
                        agent.config.allowed_existing_write_files = (
                            {Path(mf).name for mf in mentioned_files}
                            | {Path(p).name for p in fact_files}
                            | last_failed_files
                            if mentioned_files
                            else None
                        )
                        try:
                            try:
                                step_res = agent.run(
                                    step_prompt,
                                    cancel_event=cancel_ev,
                                )
                            finally:
                                agent.config.allowed_existing_write_files = prev_allowed
                        except Exception as exc:
                            import traceback as _tb

                            statuses[idx] = "failed"
                            agent.event_bus.emit(
                                PlanUpdated(steps=tuple(zip(statuses, all_steps, strict=True)))
                            )
                            from butter.ui.events import ErrorEvent

                            agent.event_bus.emit(
                                ErrorEvent(message=str(exc), details=_tb.format_exc())
                            )
                            agent.event_bus.emit(
                                ContextNotice(
                                    message=(
                                        f"[{label}] Step {idx + 1}/{len(steps)} failed: {exc}"
                                    )
                                )
                            )
                            agent.event_bus.emit(
                                TaskFinished(
                                    reason="error",
                                    turns=idx + 1,
                                    tool_calls_count=total_tools,
                                    text=f"Stopped at Step {idx + 1}/{len(steps)}: {exc}",
                                )
                            )
                            return
                        total_tools += int(getattr(step_res, "tool_calls_count", 0) or 0)
                        step_reason = str(getattr(step_res, "reason", "done") or "done")
                        step_summary = ""
                        if agent.messages:
                            last_msg = agent.messages[-1]
                            if getattr(last_msg, "role", "") == "assistant":
                                step_summary = str(getattr(last_msg, "content", "") or "").strip()
                        short_sum = (
                            step_summary.splitlines()[0][:140]
                            if step_summary
                            else step_reason
                        )
                        completed_notes.append(f"- Step {idx + 1} ({step_text}): {short_sum}")
                        if cancel_ev.is_set():
                            break
                        if step_reason not in ("done", "completed", "ok") or (
                            step_cmd_failed[0] and not step_recovered[0]
                        ):
                            statuses[idx] = "failed"
                            agent.event_bus.emit(
                                PlanUpdated(steps=tuple(zip(statuses, all_steps, strict=True)))
                            )
                            agent.event_bus.emit(
                                ContextNotice(
                                    message=(
                                        f"[{label}] Step {idx + 1}/{len(steps)} stopped "
                                        f"({step_reason})."
                                    )
                                )
                            )
                        else:
                            statuses[idx] = "done"
                            if step_had_failure[0] and step_recovered[0]:
                                completed_notes[-1] += " (1 failed run, fixed)"
                            agent.event_bus.emit(
                                PlanUpdated(steps=tuple(zip(statuses, all_steps, strict=True)))
                            )
                            agent.event_bus.emit(
                                ContextNotice(
                                    message=f"[{label}] Step {idx + 1}/{len(steps)} completed."
                                )
                            )
                finally:
                    agent.config.skip_post_tool_summary = prev_skip
                    unsub_stl()

                if cancel_ev.is_set():
                    for s_i, s_val in enumerate(statuses):
                        if s_val == "active":
                            statuses[s_i] = "stopped"
                    agent.event_bus.emit(
                        PlanUpdated(steps=tuple(zip(statuses, all_steps, strict=True)))
                    )
                    agent.event_bus.emit(
                        TaskFinished(
                            reason="cancelled",
                            turns=len(all_steps),
                            tool_calls_count=total_tools,
                            text="Stopped",
                        )
                    )
                    return

                statuses[-1] = "active"
                agent.event_bus.emit(
                    PlanUpdated(steps=tuple(zip(statuses, all_steps, strict=True)))
                )
                tools_md = (
                    "\n".join(serve_tool_logs[:25])
                    if serve_tool_logs
                    else "- (no tool calls)"
                )
                summary_prompt = (
                    f"Write ONLY a 1 to 2 sentence Summary of what was done for goal: {prompt}\n"
                    f"Facts:\n{tools_md}\n"
                    "Use ONLY commands and filenames present in Facts. "
                    "Do not add headings or lists."
                )
                agent.event_bus.emit(
                    ProviderCallStarted(label="Final overview & tool summary")
                )
                final_text = ""
                if m_prof.tool_reliability != "high":
                    final_text = ""
                else:
                    if agent.audit_logger is not None:
                        setattr(
                            agent.audit_logger,
                            "_trace_ctx",
                            {
                                "run_id": plan_run_id,
                                "step": len(all_steps),
                                "role": "reviewer",
                            },
                        )
                    try:
                        rev_msgs = [Message(role="user", content=summary_prompt)]
                        rev_est = agent.token_estimator.estimate_messages(
                            rev_msgs,
                            tools=None,
                            model=getattr(agent.provider, "model", None) or agent.provider.name,
                        )
                        rev_t0 = time.perf_counter()
                        final_resp = agent.provider.chat(
                            messages=rev_msgs,
                            tools=None,
                            cancel=cancel_ev,
                        )
                        rev_ms = int((time.perf_counter() - rev_t0) * 1000)
                        if agent.audit_logger is not None:
                            rm = getattr(final_resp, "metrics", None) or {}
                            r_model = getattr(agent.provider, "model", None) or agent.provider.name
                            r_ctx = rm.get("num_ctx", getattr(agent.provider, "num_ctx", None))
                            agent.audit_logger.log_event(
                                "provider_call",
                                {
                                    "run_id": plan_run_id,
                                    "step": len(all_steps),
                                    "role": "reviewer",
                                    "turn": 1,
                                    "model": r_model,
                                    "num_ctx": r_ctx,
                                    "num_messages": 1,
                                    "num_tools": 0,
                                    "est_prompt_tokens": rev_est,
                                    "ttfb_ms": rm.get("ttfb_ms"),
                                    "ttft_ms": rm.get("ttft_ms"),
                                    "total_ms": rm.get("total_ms", rev_ms),
                                    "load_duration": rm.get("load_duration"),
                                    "prompt_eval_count": rm.get("prompt_eval_count"),
                                    "prompt_eval_duration": rm.get("prompt_eval_duration"),
                                    "eval_count": rm.get("eval_count"),
                                    "eval_duration": rm.get("eval_duration"),
                                    "total_duration": rm.get("total_duration"),
                                    "done_reason": rm.get("done_reason", final_resp.finish_reason),
                                },
                            )
                        final_text = (final_resp.message.content or "").strip()
                    except Exception:
                        final_text = ""
                    finally:
                        agent.event_bus.emit(ProviderCallFinished())
                statuses[-1] = "done"
                from butter.agent.profiles import build_fact_report

                final_text = build_fact_report(
                    goal=prompt,
                    steps=list(zip(statuses[:-1], steps, strict=True)),
                    files_changed=list(fact_files.values()),
                    commands_run=fact_commands,
                    failures=fact_failures,
                    file_write_counts=file_write_counts,
                    model_summary=final_text,
                )
                agent.event_bus.emit(
                    PlanUpdated(steps=tuple(zip(statuses, all_steps, strict=True)))
                )
                agent.event_bus.emit(
                    TaskFinished(
                        reason="done",
                        turns=len(all_steps),
                        tool_calls_count=total_tools,
                        text=final_text,
                    )
                )

            state = ServeState(
                agent,
                get_settings=_get_settings,
                on_settings_update=_update_settings,
                get_models=_get_models,
                task_runner=_serve_run_task,
                auto_approve_fn=_auto_approve,
                command_fn=_run_serve_command,
                on_new_session=_serve_new_session,
            )
            srv = create_serve_server(state, host="127.0.0.1", port=0)
            url = f"http://127.0.0.1:{srv.server_address[1]}"
            print(json.dumps({"url": url, "token": state.token}), flush=True)
            try:
                srv.serve_forever()
            except KeyboardInterrupt:
                pass
            finally:
                srv.shutdown()
                srv.server_close()
                state.close()
            return 0

        if args.task and args.task.strip().lower() != "chat":
            if loaded_cfg.config.planner_mode != "off":
                print(
                    "[planner] Planned execution lands in Session 8.7; "
                    "this task runs solo.",
                    file=sys.stderr,
                )
            task_text = (
                f"{editor_context}\n\n{args.task}" if editor_context else args.task
            )
            if args.resume is None:
                code = run_single_task(agent, task_text, verbose=args.verbose)
                _emit_profile()
                return code
            store = SessionStore(workspace=agent.workspace_root)
            try:
                session_id = resolve_resume_id(store, args.resume)
                resumed = load_session_for_resume(store, session_id, agent.workspace_root)
            except SessionSelectionError as err:
                print(f"Error: {err}", file=sys.stderr)
                _emit_profile()
                return 2
            agent.messages = list(resumed.messages)
            agent._session_id = session_id
            live = LiveSession(
                store,
                session_id,
                provider=str(getattr(agent.provider, "name", "unknown")),
                model=str(getattr(agent.provider, "model", None) or loaded_cfg.config.model),
                messages=resumed.messages,
                legacy=resumed.legacy,
            )
            agent.on_message = live.persist
            print(
                f"[session] Resumed session {session_id} ({len(resumed.messages)} messages)."
            )
            code = run_single_task(agent, task_text, verbose=args.verbose, reset=False)
            live.ensure()
            _emit_profile()
            return code

        code = run_interactive_chat(
            agent,
            new_session=args.new,
            loaded_config=loaded_cfg,
            rules_loader=rules_loader,
            verbose=args.verbose,
            resume=args.resume,
            plain=args.plain,
            editor_context=editor_context,
        )
        _emit_profile()
        return code
    except KeyboardInterrupt:
        print(f"\n{format_user_error('keyboard_interrupt')}", file=sys.stderr)
        return 130
    except Exception as exc:
        kind = classify(exc)
        print(
            f"Error: {format_user_error(exc, kind=kind, workspace_root=ws_path)}",
            file=sys.stderr,
        )
        log_path = _log_cli_error(log_ws, exc, kind, verbose=args.verbose)
        if log_path is not None:
            print(f"Log: {log_path}", file=sys.stderr)
        return get_exit_code(exc, kind=kind)
    finally:
        if server is not None:
            server.stop()


if __name__ == "__main__":
    sys.exit(main())
