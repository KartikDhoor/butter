"""Doctor report for Butter self-healing (Session 7.17).

`collect_report()` gathers mostly read-only facts and `format_report()` renders
the actionable text used by `butter doctor` and `/doctor`. The only mutations
allowed are rebuilding a corrupt `index.db` and removing an orphan server that
`runtime.json` proves Butter started.

Rule R-J: doctor never performs WRITE, EXEC, or NETWORK actions on workspace
files, and never changes grants or permissions.
"""

from __future__ import annotations

import json
import shutil
import sqlite3
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import httpx

from butter.health.ledger import FailureLedger
from butter.memory.index import MemoryIndex
from butter.memory.store import MarkdownMemoryStore
from butter.providers.capability import detect_vram_mb
from butter.providers.models import ModelRegistry


@dataclass(frozen=True)
class DoctorCheck:
    """One doctor status line."""

    label: str
    status: str  # ok | warn | error
    detail: str
    fix: str = ""


@dataclass
class DoctorReport:
    """Structured doctor report rendered for the CLI."""

    checks: list[DoctorCheck] = field(default_factory=list)
    top_failures: list[dict[str, Any]] = field(default_factory=list)
    next_actions: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        """True when no check reported an error."""
        return not any(check.status == "error" for check in self.checks)

    @property
    def has_warnings(self) -> bool:
        """True when any check reported a warning."""
        return any(check.status == "warn" for check in self.checks)


def _check_python() -> DoctorCheck:
    version = ".".join(str(part) for part in sys.version_info[:3])
    ok = sys.version_info >= (3, 11)
    return DoctorCheck(
        label="Python",
        status="ok" if ok else "error",
        detail=f"{version} ({sys.executable})",
        fix="" if ok else "Install Python 3.11 or newer.",
    )


def _check_workspace(workspace_root: Path) -> DoctorCheck:
    try:
        probe = workspace_root / ".butter" / ".doctor-write-test"
        probe.parent.mkdir(parents=True, exist_ok=True)
        probe.write_text("ok", encoding="utf-8")
        probe.unlink()
    except OSError as exc:
        return DoctorCheck(
            label="Workspace",
            status="error",
            detail=f"not writable: {exc}",
            fix="Check folder permissions for the workspace and .butter/.",
        )
    layout = [
        name
        for name in ("log", "memory", "sessions", "backups")
        if (workspace_root / ".butter" / name).is_dir()
    ]
    return DoctorCheck(
        label="Workspace",
        status="ok",
        detail=f"writable; .butter/ present ({', '.join(layout) or 'empty layout'})",
    )


def _check_binary(name: str, fix: str) -> DoctorCheck:
    path = shutil.which(name)
    if path:
        return DoctorCheck(label=name, status="ok", detail=path)
    return DoctorCheck(label=name, status="warn", detail="not found on PATH", fix=fix)


def _check_index(workspace_root: Path) -> DoctorCheck:
    store = MarkdownMemoryStore(workspace_root)
    index = MemoryIndex(store)
    try:
        stats = index.reindex()
        return DoctorCheck(
            label="Memory index",
            status="ok",
            detail=(
                f"{stats.total} fact(s) indexed ({stats.indexed} new, "
                f"{stats.removed} removed)."
            ),
        )
    except Exception as exc:
        return DoctorCheck(
            label="Memory index",
            status="error",
            detail=f"unreadable: {type(exc).__name__}: {exc}",
            fix="Run 'butter reindex --rebuild'.",
        )


def _check_memory_cap(config: Any, workspace_root: Path) -> DoctorCheck:
    store = MarkdownMemoryStore(workspace_root)
    try:
        total = len(store.list())
    except Exception as exc:
        return DoctorCheck(
            label="Memory facts",
            status="warn",
            detail=f"could not read facts: {type(exc).__name__}",
            fix="Run 'butter doctor' again after checking .butter/memory/.",
        )
    soft_cap = int(getattr(config, "memory_soft_cap", 200) or 200)
    if total > soft_cap:
        return DoctorCheck(
            label="Memory facts",
            status="warn",
            detail=f"{total} facts (soft cap {soft_cap})",
            fix="Run /memory prune to remove stale or duplicate facts.",
        )
    return DoctorCheck(label="Memory facts", status="ok", detail=f"{total}/{soft_cap}")


def _check_rules(workspace_root: Path) -> DoctorCheck:
    try:
        from butter.rules import RulesLoader

        _, report = RulesLoader(workspace_root=workspace_root).render()
        return DoctorCheck(
            label="Rules budget",
            status="ok",
            detail=(
                f"{report.total_tokens}/{report.budget_tokens} tokens "
                f"({len(report.included)} file(s))"
            ),
        )
    except Exception as exc:
        return DoctorCheck(
            label="Rules budget",
            status="warn",
            detail=f"could not evaluate: {type(exc).__name__}",
            fix="Check rule file front matter in .butter/rules/.",
        )


def _check_sessions(workspace_root: Path) -> DoctorCheck:
    sessions_dir = workspace_root / ".butter" / "sessions"
    if not sessions_dir.is_dir():
        return DoctorCheck(
            label="Sessions",
            status="ok",
            detail="no session directory yet",
        )
    bad: list[str] = []
    total = 0
    for path in sorted(sessions_dir.glob("*.jsonl")):
        total += 1
        try:
            for raw in path.read_bytes().split(b"\n"):
                if not raw.strip():
                    continue
                json.loads(raw.decode("utf-8", errors="replace"))
        except Exception:
            bad.append(path.name)
    if bad:
        sample = ", ".join(bad[:3])
        return DoctorCheck(
            label="Sessions",
            status="warn",
            detail=f"{len(bad)}/{total} file(s) contain unreadable JSON lines ({sample})",
            fix="Move the broken session file aside or start a new session.",
        )
    return DoctorCheck(label="Sessions", status="ok", detail=f"{total} file(s) readable")


def _check_ollama(config: Any, probe: Any = None) -> DoctorCheck:
    provider = str(getattr(config, "provider", "ollama") or "ollama").strip().lower()
    if provider != "ollama":
        return DoctorCheck(
            label="Provider",
            status="ok",
            detail=f"{provider} configured (network probe skipped)",
        )
    url = str(getattr(config, "ollama_url", "http://localhost:11434") or "").rstrip("/")
    if probe is None and shutil.which("ollama") is None:
        return DoctorCheck(
            label="Ollama",
            status="warn",
            detail=f"not reachable at {url} (ollama binary not found)",
            fix="Install Ollama, or switch to provider=llama.",
        )
    check = probe or httpx.get
    try:
        response = check(f"{url}/api/tags", timeout=0.6, trust_env=False)
        code = int(getattr(response, "status_code", 0))
    except Exception:
        code = 0
    if code == 200:
        return DoctorCheck(label="Ollama", status="ok", detail=f"reachable at {url}")
    return DoctorCheck(
        label="Ollama",
        status="warn",
        detail=f"not reachable at {url}",
        fix="Run 'ollama serve' and pull a model, or switch to provider=llama.",
    )


def _llama_registry(config: Any, registry_path: Path | None = None) -> ModelRegistry:
    models_dir = str(getattr(config, "llama_models_dir", "") or "")
    return ModelRegistry(
        path=registry_path,
        models_dir=Path(models_dir).expanduser() if models_dir.strip() else None,
    )


def _check_llama_registry(config: Any, registry_path: Path | None = None) -> DoctorCheck:
    registry = _llama_registry(config, registry_path=registry_path)
    entries = registry.entries()
    missing = [entry.name for entry in entries if not entry.exists()]
    if missing:
        return DoctorCheck(
            label="Model registry",
            status="warn",
            detail=f"{len(missing)}/{len(entries)} entry(ies) missing: {', '.join(missing[:3])}",
            fix="Run 'butter model pull' or 'butter model rm' for missing entries.",
        )
    return DoctorCheck(
        label="Model registry", status="ok", detail=f"{len(entries)} valid entry(ies)"
    )


def _check_vram(config: Any) -> DoctorCheck:
    vram_mb, source = detect_vram_mb(int(getattr(config, "llama_vram_mb", 0) or 0))
    if vram_mb > 0:
        return DoctorCheck(label="GPU / VRAM", status="ok", detail=f"{vram_mb} MB ({source})")
    return DoctorCheck(
        label="GPU / VRAM",
        status="warn",
        detail="unknown (no nvidia-smi; CPU or non-NVIDIA GPU)",
        fix="Set [llama] vram_mb if you know your VRAM; CPU runs still work.",
    )


def _check_disk(workspace_root: Path) -> DoctorCheck:
    try:
        free_gb = shutil.disk_usage(workspace_root).free / 1e9
    except OSError:
        return DoctorCheck(label="Disk free", status="warn", detail="unknown")
    status = "warn" if free_gb < 2.0 else "ok"
    fix = "Free at least 2 GB before downloading GGUF models." if status == "warn" else ""
    return DoctorCheck(
        label="Disk free", status=status, detail=f"{free_gb:.2f} GB free", fix=fix
    )


def _check_llama_runtime(
    config: Any,
    *,
    version_runner: Any = None,
    flags_runner: Any = None,
) -> DoctorCheck:
    """Check the `llama-server` binary, version string, and supported flags."""
    from butter.providers.llama_server import (
        LlamaServerManager,
        LlamaServerMissing,
        LlamaSettings,
        _default_help_runner,
    )

    manager = LlamaServerManager(
        workspace_root=Path("."),
        settings=LlamaSettings(
            binary=str(getattr(config, "llama_binary", "auto") or "auto"),
            attach=str(getattr(config, "llama_attach", "") or ""),
        ),
        help_runner=flags_runner or _default_help_runner,
    )
    try:
        binary = manager.resolve_binary()
    except LlamaServerMissing as exc:
        return DoctorCheck(
            label="llama-server runtime",
            status="warn",
            detail="binary not found",
            fix=str(exc),
        )
    flags = manager.load_supported_flags()
    version = ""
    runner = version_runner or _run_version
    try:
        version = str(runner([str(binary), "--version"])).strip().splitlines()[0]
    except (OSError, IndexError, subprocess.SubprocessError):
        version = "version unknown"
    return DoctorCheck(
        label="llama-server runtime",
        status="ok",
        detail=f"{binary.name} ({version}); {len(flags)} supported flags",
    )


def _run_version(argv: list[str]) -> str:
    """Read the first line of `llama-server --version` with a short timeout."""
    completed = subprocess.run(
        argv,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=2.0,
        check=False,
    )
    return f"{completed.stdout}\n{completed.stderr}"


def _check_self_test_age(config: Any, registry_path: Path | None = None) -> DoctorCheck:
    """Report the recorded tool-call self-test state and last-used age."""
    registry = _llama_registry(config, registry_path=registry_path)
    entries = registry.entries()
    failed = [entry.name for entry in entries if entry.tool_call_ok == "no"]
    untested = [entry.name for entry in entries if not entry.tool_call_ok.strip()]
    if failed:
        return DoctorCheck(
            label="Tool-call self-test",
            status="warn",
            detail=f"failed for {', '.join(failed[:3])}",
            fix="Run 'butter model tune <name>' to find working GPU settings.",
        )
    if untested:
        return DoctorCheck(
            label="Tool-call self-test",
            status="warn",
            detail=f"not yet recorded for {', '.join(untested[:3])}",
            fix="Run 'butter model tune <name>' to verify tool calling.",
        )
    dates = [entry.last_used for entry in entries if entry.last_used]
    age_note = f" (last used {max(dates)})" if dates else ""
    return DoctorCheck(
        label="Tool-call self-test",
        status="ok",
        detail=f"{len(entries)} model(s) passed{age_note}",
    )


def _check_runtime_orphan(
    workspace_root: Path,
    *,
    pid_alive: Any = None,
    command_matches: Any = None,
    kill_pid_tree: Any = None,
) -> DoctorCheck:
    """Remove an orphan server that `runtime.json` proves Butter started."""
    from butter.providers.llama_server import (
        LlamaServerManager,
        _default_command_matches,
        _default_kill_pid_tree,
        _default_pid_alive,
    )

    manager = LlamaServerManager(
        workspace_root=workspace_root,
        pid_alive=pid_alive or _default_pid_alive,
        command_matches=command_matches or _default_command_matches,
        kill_pid_tree=kill_pid_tree or _default_kill_pid_tree,
    )
    record_path = manager.runtime_path
    if not record_path.is_file():
        return DoctorCheck(label="Runtime orphan", status="ok", detail="none")
    killed = manager.cleanup_orphan()
    if killed:
        return DoctorCheck(
            label="Runtime orphan",
            status="warn",
            detail=f"stopped orphan llama-server pid {killed} recorded in runtime.json",
        )
    return DoctorCheck(
        label="Runtime orphan",
        status="ok",
        detail="stale runtime.json record removed",
    )


def _check_offline(config: Any) -> DoctorCheck:
    offline = bool(getattr(config, "offline", False))
    no_web = bool(getattr(config, "no_web", False))
    detail = (
        "offline; local providers only"
        if offline
        else ("no_web; network tools disabled" if no_web else "online")
    )
    return DoctorCheck(label="Offline mode", status="ok", detail=detail)


def collect_report(
    workspace_root: Path,
    config: Any,
    *,
    quick: bool = False,
    ollama_probe: Any = None,
    llama_version_runner: Any = None,
    llama_flags_runner: Any = None,
    runtime_pid_alive: Any = None,
    runtime_command_matches: Any = None,
    runtime_kill_pid_tree: Any = None,
    registry_path: Path | None = None,
) -> DoctorReport:
    """Collect a read-only environment and failure report."""
    report = DoctorReport()
    report.checks.append(_check_python())
    report.checks.append(_check_workspace(workspace_root))
    report.checks.append(_check_index(workspace_root))
    report.checks.append(_check_memory_cap(config, workspace_root))
    report.checks.append(_check_rules(workspace_root))
    report.checks.append(_check_sessions(workspace_root))
    report.checks.append(_check_offline(config))
    report.checks.append(
        _check_binary(
            "ollama",
            "Install Ollama from https://ollama.com or use provider=llama.",
        )
    )
    report.checks.append(
        _check_binary(
            "llama-server",
            "Install llama.cpp and add llama-server to PATH, or set llama.binary.",
        )
    )
    if not quick:
        report.checks.append(_check_ollama(config, probe=ollama_probe))
        report.checks.append(
            _check_llama_runtime(
                config,
                version_runner=llama_version_runner,
                flags_runner=llama_flags_runner,
            )
        )
        report.checks.append(_check_llama_registry(config, registry_path=registry_path))
        report.checks.append(_check_self_test_age(config, registry_path=registry_path))
        report.checks.append(_check_vram(config))
        report.checks.append(_check_disk(workspace_root))
        report.checks.append(
            _check_runtime_orphan(
                workspace_root,
                pid_alive=runtime_pid_alive,
                command_matches=runtime_command_matches,
                kill_pid_tree=runtime_kill_pid_tree,
            )
        )

    ledger = FailureLedger(workspace_root)
    try:
        ledger.rebuild()
    except sqlite3.Error:
        pass
    for summary in ledger.top_classes(days=7, limit=5):
        report.top_failures.append(
            {
                "error_class": summary.error_class,
                "count": summary.count,
                "tools": list(summary.tools),
                "models": list(summary.models),
                "action": summary.action,
            }
        )
        action = f"{summary.error_class}: {summary.action}"
        if action not in report.next_actions:
            report.next_actions.append(action)

    if not report.next_actions:
        report.next_actions.append("No recent failures recorded. You're good to go.")
    return report


def format_report(report: DoctorReport) -> str:
    """Render a human-readable doctor report."""
    lines = ["Butter doctor", ""]
    for check in report.checks:
        mark = {"ok": "OK", "warn": "WARN", "error": "FAIL"}.get(check.status, check.status)
        lines.append(f"[{mark}] {check.label}: {check.detail}")
        if check.fix:
            lines.append(f"      fix: {check.fix}")
    lines.append("")
    lines.append("Top failures (last 7 days):")
    if not report.top_failures:
        lines.append("  (none)")
    else:
        for item in report.top_failures:
            tools = ", ".join(item["tools"]) or "-"
            models = ", ".join(item["models"]) or "-"
            lines.append(
                f"  - {item['error_class']}: {item['count']}  tools={tools}  models={models}"
            )
            lines.append(f"    next: {item['action']}")
    lines.append("")
    lines.append("Next actions:")
    for action in report.next_actions[:5]:
        lines.append(f"  - {action}")
    return "\n".join(lines)


def doctor_exit_code(report: DoctorReport) -> int:
    """Return 2 for errors, 1 for warnings, 0 for all OK."""
    if not report.ok:
        return 2
    return 1 if report.has_warnings else 0


def run_doctor(
    workspace_root: Path,
    config: Any,
    *,
    quick: bool = False,
    ollama_probe: Any = None,
    **collect_kwargs: Any,
) -> tuple[DoctorReport, str]:
    """Collect and format the doctor report."""
    report = collect_report(
        workspace_root, config, quick=quick, ollama_probe=ollama_probe, **collect_kwargs
    )
    return report, format_report(report)


def check_web_and_mcp_health(
    *,
    searxng_url: str = "",
    searxng_allow_private: bool = False,
    searxng_settings_path: Path | None = None,
    llama_ports: tuple[int, ...] = (8080, 8081),
    mcp_servers: tuple[Any, ...] = (),
) -> list[DoctorCheck]:
    """Check SearXNG loopback/secret/port rules and MCP pinning/SHA-256 (8.21-8.22)."""
    from urllib.parse import urlsplit

    from butter.mcp.policy import check_npx_pinned, verify_local_entry_sha256

    checks: list[DoctorCheck] = []
    if searxng_url:
        parsed = urlsplit(searxng_url.strip())
        host = (parsed.hostname or "").lower()
        port = parsed.port or (443 if parsed.scheme == "https" else 80)
        if host not in ("127.0.0.1", "localhost", "::1"):
            checks.append(
                DoctorCheck(
                    label="SearXNG binding",
                    status="warn",
                    detail=(
                        f"Non-loopback SearXNG URL '{searxng_url}' "
                        f"(allow_private={searxng_allow_private})."
                    ),
                    fix="Bind SearXNG to 127.0.0.1 or use https.",
                )
            )
        else:
            checks.append(
                DoctorCheck(
                    label="SearXNG binding",
                    status="ok",
                    detail=f"Loopback SearXNG URL {searxng_url}",
                )
            )
        if port in llama_ports:
            checks.append(
                DoctorCheck(
                    label="SearXNG port",
                    status="warn",
                    detail=f"SearXNG port {port} overlaps llama-server port range.",
                    fix="Use port 8888 for SearXNG.",
                )
            )
    if searxng_settings_path is not None and searxng_settings_path.is_file():
        text = searxng_settings_path.read_text(encoding="utf-8", errors="replace")
        if "ultrasecretkey" in text or "changeme" in text:
            checks.append(
                DoctorCheck(
                    label="SearXNG secret_key",
                    status="warn",
                    detail="Default SearXNG secret_key detected in settings.yml.",
                    fix="Run `butter search setup --write-config` to generate a random key.",
                )
            )

    for srv in mcp_servers:
        ok_pin, pin_msg = check_npx_pinned(
            getattr(srv, "command", ""), getattr(srv, "args", ())
        )
        if not ok_pin:
            checks.append(
                DoctorCheck(
                    label=f"MCP pinning ({getattr(srv, 'name', 'server')})",
                    status="warn",
                    detail=pin_msg,
                    fix="Pin package@x.y.z in mcp.toml.",
                )
            )
        entry_path = getattr(srv, "entry_path", "")
        entry_sha = getattr(srv, "entry_sha256", "")
        if entry_path and entry_sha:
            ok_sha, sha_msg = verify_local_entry_sha256(entry_path, entry_sha)
            if not ok_sha:
                checks.append(
                    DoctorCheck(
                        label=f"MCP integrity ({getattr(srv, 'name', 'server')})",
                        status="warn",
                        detail=sha_msg,
                        fix="Verify the local MCP build and update entry_sha256.",
                    )
                )
    return checks
