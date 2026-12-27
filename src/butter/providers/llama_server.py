"""Managed `llama-server` runtime for Butter (Session 7.12).

Butter can start, supervise, and stop a local `llama-server` process bound to
127.0.0.1 only, then talk to it through the existing OpenAI-compatible adapter.
In attach mode Butter uses an already running server and never starts or stops
a process. `.butter/runtime.json` records the child PID so a crashed Butter can
clean up its orphan on the next start.

See `docs/adr/ADR-15-llama-runtime-and-model-registry.md`.
"""

from __future__ import annotations

import json
import os
import re
import secrets
import shutil
import socket
import subprocess
import sys
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import httpx

from butter.tools.shell import _kill_process_tree

HOST = "127.0.0.1"
DEFAULT_PORT_RANGE: tuple[int, int] = (8080, 8099)
DEFAULT_HEALTH_TIMEOUT = 120.0
HEALTH_POLL_INTERVAL = 0.5
RUNTIME_FILENAME = "runtime.json"
_HELP_TIMEOUT = 20.0
_FLAG_RE = re.compile(r"(?<![\w-])(--[A-Za-z0-9][A-Za-z0-9-]*)")

INSTALL_OPTIONS = (
    "Install llama.cpp (Windows: winget install llama.cpp, or download a release "
    "from https://github.com/ggml-org/llama.cpp/releases), then add "
    "llama-server to PATH or set llama.binary in ~/.butter/config.toml "
    '(for example binary = "C:/tools/llama/llama-server.exe").'
)


class LlamaServerError(RuntimeError):
    """Raised when the managed server cannot be found, started, or health-checked."""


class LlamaServerMissing(LlamaServerError):
    """Raised when no `llama-server` binary can be found."""


class LlamaServerStartError(LlamaServerError):
    """Raised when the server process exits or never becomes healthy."""


class LlamaServerHealthTimeout(LlamaServerStartError):
    """Raised when the health endpoint does not answer before the timeout."""


@dataclass
class LlamaSettings:
    """Settings that shape the command line Butter builds for `llama-server`."""

    binary: str = "auto"
    attach: str = ""
    ctx: int = 8192
    ngl: int = 0
    kv_cache: str = "q8_0"
    flash_attn: bool = True
    parallel: int = 1


@dataclass
class RuntimeRecord:
    """Content of `.butter/runtime.json`."""

    pid: int
    port: int
    base_url: str
    binary: str
    started_at: str
    started_by: str = "butter"

    def to_dict(self) -> dict[str, Any]:
        return {
            "pid": self.pid,
            "port": self.port,
            "base_url": self.base_url,
            "binary": self.binary,
            "started_at": self.started_at,
            "started_by": self.started_by,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> RuntimeRecord:
        return cls(
            pid=int(data["pid"]),
            port=int(data.get("port", 0)),
            base_url=str(data.get("base_url", "")),
            binary=str(data.get("binary", "")),
            started_at=str(data.get("started_at", "")),
            started_by=str(data.get("started_by", "butter")),
        )


def parse_help_output(text: str) -> set[str]:
    """Return the `--flag` names that appear in `llama-server --help` output."""
    return {match.group(1) for match in _FLAG_RE.finditer(text or "")}


def _flash_attn_value(help_text: str) -> list[str]:
    """Return the value for `--flash-attn`; newer builds accept on/off/auto."""
    for line in (help_text or "").splitlines():
        if "--flash-attn" in line and re.search(r"\bon\b", line):
            return ["on"]
    return []


def _port_is_free(port: int) -> bool:
    """Return True when 127.0.0.1:port can be bound right now."""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            sock.bind((HOST, port))
        except OSError:
            return False
    return True


def pick_free_port(
    port_range: tuple[int, int] = DEFAULT_PORT_RANGE,
    is_free: Callable[[int], bool] | None = None,
) -> int:
    """Return the first free port in `port_range`; raise when none is free."""
    check = is_free or _port_is_free
    lo, hi = port_range
    for port in range(lo, hi + 1):
        if check(port):
            return port
    raise LlamaServerError(
        f"No free port in {lo}-{hi}. Stop the other local server or widen llama.port_range."
    )


def _default_probe(port: int) -> bool:
    """Return True when the local health endpoint answers HTTP 200."""
    try:
        response = httpx.get(
            f"http://{HOST}:{port}/health",
            timeout=1.0,
            trust_env=False,
            follow_redirects=False,
        )
    except httpx.HTTPError:
        return False
    return response.status_code == 200


def _default_help_runner(argv: list[str]) -> str:
    """Run `llama-server --help` and return combined stdout/stderr text."""
    completed = subprocess.run(
        argv,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=_HELP_TIMEOUT,
        check=False,
    )
    return f"{completed.stdout}\n{completed.stderr}"


def _default_spawn(argv: list[str], cwd: Path) -> Any:
    """Start the server as a child process with captured-free, detached stdio."""
    kwargs: dict[str, Any] = {
        "cwd": str(cwd),
        "stdout": subprocess.DEVNULL,
        "stderr": subprocess.DEVNULL,
    }
    if sys.platform == "win32":
        kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    return subprocess.Popen(argv, **kwargs)


def _default_pid_alive(pid: int) -> bool:
    """Return True when a process with this PID exists."""
    if pid <= 0:
        return False
    if sys.platform == "win32":
        try:
            completed = subprocess.run(
                ["tasklist", "/FI", f"PID eq {pid}", "/FO", "CSV", "/NH"],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=10,
                check=False,
            )
        except (OSError, subprocess.SubprocessError):
            return False
        out = (completed.stdout or "").strip().lower()
        return f'"{pid}"' in out
    try:
        os.kill(pid, 0)
    except OSError:
        return False
    return True


def _default_command_matches(pid: int, binary_name: str) -> bool:
    """Return True when the process image name matches the recorded binary."""
    expected = Path(binary_name).name.lower()
    if not expected:
        return False
    if sys.platform == "win32":
        try:
            completed = subprocess.run(
                ["tasklist", "/FI", f"PID eq {pid}", "/FO", "CSV", "/NH"],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=10,
                check=False,
            )
        except (OSError, subprocess.SubprocessError):
            return False
        first = (completed.stdout or "").split(",", 1)[0].strip().strip('"').lower()
        return first == expected
    cmdline = Path(f"/proc/{pid}/cmdline")
    try:
        data = cmdline.read_bytes().decode("utf-8", errors="replace")
    except OSError:
        return False
    parts = [p.lower() for p in data.split("\x00") if p]
    return any(Path(part).name == expected for part in parts)


def _default_kill_pid_tree(pid: int) -> None:
    """Stop an orphan process tree that Butter recorded in runtime.json."""
    if sys.platform == "win32":
        subprocess.run(
            ["taskkill", "/F", "/T", "/PID", str(pid)],
            capture_output=True,
            check=False,
        )
        return
    try:
        os.kill(pid, 15)
    except OSError:
        pass


def _atomic_write_json(path: Path, data: dict[str, Any]) -> None:
    """Write JSON atomically so a crash cannot leave a half-written file."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(data, indent=2), encoding="utf-8")
    os.replace(tmp, path)


@dataclass
class LlamaServerManager:
    """Find, start, health-check, and stop one local `llama-server` process."""

    workspace_root: Path
    settings: LlamaSettings = field(default_factory=LlamaSettings)
    port_range: tuple[int, int] = DEFAULT_PORT_RANGE
    health_timeout: float = DEFAULT_HEALTH_TIMEOUT
    poll_interval: float = HEALTH_POLL_INTERVAL
    binary_path: Path | None = None
    help_runner: Callable[[list[str]], str] = _default_help_runner
    spawn: Callable[[list[str], Path], Any] = _default_spawn
    health_probe: Callable[[int], bool] = _default_probe
    is_free: Callable[[int], bool] | None = None
    pid_alive: Callable[[int], bool] = _default_pid_alive
    command_matches: Callable[[int, str], bool] = _default_command_matches
    kill_pid_tree: Callable[[int], None] = _default_kill_pid_tree
    sleep: Callable[[float], None] = time.sleep
    clock: Callable[[], float] = time.monotonic
    warnings: list[str] = field(default_factory=list)

    def __post_init__(self) -> None:
        self.workspace_root = Path(self.workspace_root)
        self._proc: Any = None
        self._port: int = 0
        self._api_key: str = ""
        self._base_url: str = ""
        self._attach_url: str = ""
        self._supported: set[str] | None = None
        self._help_text: str = ""
        self._started_by_us = False
        self._settings = self.settings
        self._model_path: str = ""
        self._last_ctx: int = self.settings.ctx
        self._last_ngl: int = self.settings.ngl

    # -- properties -----------------------------------------------------------

    @property
    def runtime_path(self) -> Path:
        """Path of the PID/port record `.butter/runtime.json`."""
        return self.workspace_root / ".butter" / RUNTIME_FILENAME

    @property
    def base_url(self) -> str:
        """OpenAI-compatible base URL of the active server."""
        return self._base_url

    @property
    def port(self) -> int:
        """Port the active server listens on."""
        return self._port

    @property
    def api_key(self) -> str:
        """Per-run API key passed to the server, kept in memory only."""
        return self._api_key

    @property
    def pid(self) -> int:
        """PID of the server process this manager started (0 in attach mode)."""
        proc = self._proc
        return int(getattr(proc, "pid", 0)) if proc is not None else 0

    @property
    def started_by_us(self) -> bool:
        """True when this manager started the running server process."""
        return self._started_by_us

    @property
    def attach_mode(self) -> bool:
        """True when settings request attach mode."""
        return bool(str(self._settings.attach or "").strip())

    def is_alive(self) -> bool:
        """Return True when the active server still answers its health endpoint."""
        port = self._port
        if port <= 0:
            return False
        if self._started_by_us:
            proc = self._proc
            if proc is None or proc.poll() is not None:
                return False
        return self.health_probe(port)

    def recover(
        self,
        model_path: str = "",
        *,
        on_status: Callable[[str], None] | None = None,
        fallback: bool = True,
    ) -> "LlamaServerManager":
        """Restart a dead managed server on the same port and API key.

        In attach mode no process is owned, so a dead server is reported as an
        error instead of spawning anything. When `fallback` is True and the
        same settings fail to start, progressively smaller ctx/ngl settings are
        tried (OOM fallback).
        """
        path = model_path or self._model_path
        if self.attach_mode:
            if self.is_alive():
                return self
            raise LlamaServerStartError(
                "llama-server is not answering in attach mode. Butter does not "
                "start or stop attached servers; start it manually or disable "
                "llama.attach."
            )
        if not path:
            raise LlamaServerError(
                "A local GGUF model path is required to recover llama-server."
            )
        if self.is_alive():
            return self
        port = self._port or pick_free_port(self.port_range, self.is_free)
        api_key = self._api_key or secrets.token_hex(16)
        base_url = f"http://{HOST}:{port}/v1"
        ctx = self._last_ctx
        ngl = self._last_ngl
        from butter.providers.capability import oom_fallback_steps

        attempts = [(ctx, ngl)]
        if fallback:
            attempts.extend(
                (step.ctx, step.ngl) for step in oom_fallback_steps(ctx, ngl)
            )
        last_exc: LlamaServerError | None = None
        for index, (try_ctx, try_ngl) in enumerate(attempts):
            if on_status is not None and index > 0:
                on_status(
                    f"llama-server recovery failed; retrying with ctx={try_ctx}, "
                    f"ngl={try_ngl} (attempt {index + 1}/{len(attempts)})."
                )
            self.stop()
            self.cleanup_orphan()
            try:
                self._start_once(
                    path,
                    ctx=try_ctx,
                    ngl=try_ngl,
                    on_status=on_status,
                    port=port,
                    api_key=api_key,
                    base_url_override=base_url,
                )
                self._model_path = path
                self._last_ctx = try_ctx
                self._last_ngl = try_ngl
                return self
            except LlamaServerStartError as exc:
                last_exc = exc
        assert last_exc is not None
        raise last_exc

    def attach_base_url(self) -> str:
        """Resolve the attach-mode base URL from settings."""
        raw = str(self._settings.attach or "").strip()
        if not raw:
            return ""
        if raw.lower() in ("1", "true", "yes", "on"):
            from butter.providers.cloud import llama_default_base_url

            return llama_default_base_url()
        url = raw.rstrip("/")
        if not url.endswith("/v1"):
            url = f"{url}/v1"
        return url

    # -- binary and flags -----------------------------------------------------

    def resolve_binary(self) -> Path:
        """Find the `llama-server` binary from config, then PATH."""
        if self.binary_path is not None:
            return self.binary_path
        configured = (self._settings.binary or "").strip()
        if configured and configured.lower() != "auto":
            candidate = Path(os.path.expanduser(configured))
            if candidate.is_file():
                return candidate
            raise LlamaServerMissing(
                f"llama-server binary not found at '{configured}'. {INSTALL_OPTIONS}"
            )
        names = ("llama-server.exe", "llama-server") if sys.platform == "win32" else (
            "llama-server",
        )
        for name in names:
            found = shutil.which(name)
            if found:
                return Path(found)
        raise LlamaServerMissing(
            "llama-server was not found on PATH. "
            f"{INSTALL_OPTIONS} Config key: llama.binary."
        )

    def _argv_prefix(self, binary: Path) -> list[str]:
        """Return the argv prefix used to execute `binary`."""
        if binary.suffix.lower() == ".py":
            return [sys.executable, str(binary)]
        return [str(binary)]

    def load_supported_flags(self) -> set[str]:
        """Parse `--help` once and cache the supported flag names."""
        if self._supported is not None:
            return self._supported
        binary = self.resolve_binary()
        try:
            text = self.help_runner([*self._argv_prefix(binary), "--help"])
        except (OSError, subprocess.SubprocessError) as exc:
            self.warnings.append(
                f"Could not read 'llama-server --help' ({type(exc).__name__}); "
                "optional server flags are not passed."
            )
            self._supported = set()
            self._help_text = ""
            return self._supported
        self._help_text = text or ""
        self._supported = parse_help_output(self._help_text)
        return self._supported

    def build_args(
        self,
        model_path: str,
        *,
        port: int,
        ctx: int | None = None,
        ngl: int | None = None,
        api_key: str = "",
        supported: set[str] | None = None,
    ) -> list[str]:
        """Build the server argument list, dropping flags this build lacks."""
        flags = supported if supported is not None else self.load_supported_flags()
        ctx_value = self._settings.ctx if ctx is None else ctx
        ngl_value = self._settings.ngl if ngl is None else ngl
        args: list[str] = [
            "--model",
            str(model_path),
            "--host",
            HOST,
            "--port",
            str(port),
        ]
        dropped: list[str] = []
        optional: list[tuple[str, list[str]]] = [
            ("--ctx-size", [str(ctx_value)]),
            ("--n-gpu-layers", [str(ngl_value)]),
            ("--jinja", []),
            (
                "--flash-attn",
                _flash_attn_value(self._help_text)
                if self._settings.flash_attn and "--flash-attn" in flags
                else [],
            ),
            ("--cache-type-k", [self._settings.kv_cache] if self._settings.kv_cache else []),
            ("--cache-type-v", [self._settings.kv_cache] if self._settings.kv_cache else []),
            ("--parallel", [str(max(1, self._settings.parallel))]),
            ("--api-key", [api_key] if api_key else []),
        ]
        for flag, values in optional:
            if flag == "--flash-attn":
                if not self._settings.flash_attn:
                    continue
                if flag not in flags:
                    dropped.append(flag)
                    continue
                args.extend([flag, *values])
                continue
            if flag not in flags:
                dropped.append(flag)
                continue
            args.extend([flag, *values])
        if dropped:
            unique = sorted(set(dropped))
            message = (
                "This llama-server build does not support: "
                + ", ".join(unique)
                + ". Continuing without those flags."
            )
            if message not in self.warnings:
                self.warnings.append(message)
        return args

    # -- runtime record and orphans -------------------------------------------

    def cleanup_orphan(self) -> int | None:
        """Stop a recorded orphan server that Butter started, if still alive."""
        path = self.runtime_path
        if not path.is_file():
            return None
        try:
            record = RuntimeRecord.from_dict(json.loads(path.read_text(encoding="utf-8")))
        except (OSError, ValueError, KeyError, TypeError):
            self._remove_runtime_record()
            return None
        if record.started_by != "butter" or not self.pid_alive(record.pid):
            self._remove_runtime_record()
            return None
        binary_name = record.binary or str(self._settings.binary or "")
        if binary_name and binary_name.lower() != "auto" and not self.command_matches(
            record.pid, binary_name
        ):
            self._remove_runtime_record()
            return None
        self.kill_pid_tree(record.pid)
        self._remove_runtime_record()
        return record.pid

    def _write_runtime_record(self, pid: int, port: int) -> None:
        record = RuntimeRecord(
            pid=pid,
            port=port,
            base_url=self._base_url,
            binary=str(self._binary_name_for_record()),
            started_at=datetime.now(timezone.utc).isoformat(timespec="seconds"),
        )
        _atomic_write_json(self.runtime_path, record.to_dict())

    def _binary_name_for_record(self) -> str:
        binary = self.binary_path or (self._settings.binary or "llama-server")
        return str(binary)

    def _remove_runtime_record(self) -> None:
        try:
            self.runtime_path.unlink()
        except OSError:
            pass

    # -- lifecycle ------------------------------------------------------------

    def start(
        self,
        model_path: str = "",
        *,
        ctx: int | None = None,
        ngl: int | None = None,
        on_status: Callable[[str], None] | None = None,
        fallback: bool = False,
    ) -> "LlamaServerManager":
        """Start the server (or attach), wait for health, and return self."""
        if self.attach_mode:
            return self.attach(on_status=on_status)
        if not model_path:
            raise LlamaServerError(
                "A local GGUF model path is required when llama.attach is off. "
                "Run 'butter model pull <repo:quant>' first."
            )
        settings = self._settings
        start_ctx = settings.ctx if ctx is None else ctx
        start_ngl = settings.ngl if ngl is None else ngl
        from butter.providers.capability import oom_fallback_steps

        attempts = [ (start_ctx, start_ngl) ]
        if fallback:
            attempts.extend(
                (step.ctx, step.ngl)
                for step in oom_fallback_steps(start_ctx, start_ngl)
            )
        last_exc: LlamaServerError | None = None
        for index, (try_ctx, try_ngl) in enumerate(attempts):
            if index > 0 and on_status is not None:
                on_status(
                    f"llama-server failed to start; retrying with ctx={try_ctx}, "
                    f"ngl={try_ngl} (attempt {index + 1}/{len(attempts)})."
                )
            try:
                self._start_once(
                    model_path,
                    ctx=try_ctx,
                    ngl=try_ngl,
                    on_status=on_status,
                )
                return self
            except LlamaServerStartError as exc:
                last_exc = exc
                self.stop()
        assert last_exc is not None
        raise last_exc

    def attach(self, on_status: Callable[[str], None] | None = None) -> "LlamaServerManager":
        """Attach to an already running server; never spawn or stop a process."""
        url = self.attach_base_url()
        if not url:
            raise LlamaServerError("Attach mode has no base URL.")
        parsed_port = _url_port(url)
        if on_status is not None:
            on_status(f"Checking llama-server at {url} ...")
        if not self.health_probe(parsed_port):
            raise LlamaServerHealthTimeout(
                f"No healthy llama-server answered at {url}. Start it first or "
                "turn off llama.attach."
            )
        self._attach_url = url
        self._port = parsed_port
        self._base_url = url
        self._api_key = ""
        self._started_by_us = False
        return self

    def _start_once(
        self,
        model_path: str,
        *,
        ctx: int,
        ngl: int,
        on_status: Callable[[str], None] | None,
        port: int | None = None,
        api_key: str | None = None,
        base_url_override: str | None = None,
    ) -> None:
        self.cleanup_orphan()
        binary = self.resolve_binary()
        flags = self.load_supported_flags()
        if port is None:
            port = pick_free_port(self.port_range, self.is_free)
        if api_key is None:
            api_key = secrets.token_hex(16)
        args = self.build_args(
            model_path, port=port, ctx=ctx, ngl=ngl, api_key=api_key, supported=flags
        )
        if on_status is not None:
            on_status(f"Starting llama-server on {HOST}:{port} ...")
        try:
            proc = self.spawn([*self._argv_prefix(binary), *args], self.workspace_root)
        except OSError as exc:
            raise LlamaServerMissing(
                f"Could not start llama-server ({exc}). {INSTALL_OPTIONS}"
            ) from exc
        self._proc = proc
        self._port = port
        self._api_key = api_key
        self._base_url = base_url_override or f"http://{HOST}:{port}/v1"
        self._started_by_us = True
        self._model_path = model_path
        self._last_ctx = ctx
        self._last_ngl = ngl
        self._write_runtime_record(proc.pid, port)
        started = self.clock()
        while True:
            returncode = proc.poll()
            if returncode is not None:
                raise LlamaServerStartError(
                    f"llama-server exited during startup (exit code {returncode}). "
                    "The model may be too large for available memory; "
                    "try fewer GPU layers or a smaller context."
                )
            if self.health_probe(port):
                break
            elapsed = self.clock() - started
            if elapsed >= self.health_timeout:
                raise LlamaServerHealthTimeout(
                    f"llama-server did not become healthy within "
                    f"{int(self.health_timeout)}s on port {port}."
                )
            if on_status is not None:
                on_status(f"Waiting for llama-server health ... {int(elapsed)}s")
            self.sleep(self.poll_interval)

    def stop(self) -> None:
        """Stop the server Butter started; no-op in attach mode or after exit."""
        proc = self._proc
        self._proc = None
        if proc is None:
            return
        try:
            _kill_process_tree(proc)
        except OSError:
            pass
        self._started_by_us = False
        self._remove_runtime_record()


def _url_port(url: str) -> int:
    """Read the port from an http URL (default 80/443 by scheme)."""
    from urllib.parse import urlsplit

    parsed = urlsplit(url)
    if parsed.port is not None:
        return parsed.port
    return 443 if parsed.scheme == "https" else 80
