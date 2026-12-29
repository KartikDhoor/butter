"""Auto-start local Ollama or fall back to managed llama-server (Session 9.3)."""

from __future__ import annotations

import os
import shutil
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx

from butter.providers.llama_server import LlamaServerManager


@dataclass
class RuntimeReady:
    """Result of probing or auto-starting a local LLM runtime."""

    backend: str  # "ollama" | "llama-server" | "none"
    base_url: str = ""
    started_ollama: bool = False
    llama_manager: LlamaServerManager | None = None
    message: str = ""


def _probe_ollama(ollama_url: str, *, timeout_s: float = 1.0) -> bool:
    """Return True when Ollama responds on ``/api/tags``."""
    url = ollama_url.rstrip("/") + "/api/tags"
    try:
        resp = httpx.get(url, timeout=timeout_s)
        return resp.status_code == 200
    except Exception:
        return False


def _find_first_gguf(models_dir: Path) -> Path | None:
    """Return the first ``*.gguf`` model file in ``models_dir``, if any."""
    if not models_dir.is_dir():
        return None
    for candidate in sorted(models_dir.rglob("*.gguf")):
        if candidate.is_file():
            return candidate
    return None


def ensure_local_runtime(
    ollama_url: str,
    workspace_root: Path,
    *,
    models_dir: Path | None = None,
    timeout_s: float = 5.0,
    probe_fn: Any = None,
    which_fn: Any = None,
    popen_fn: Any = None,
) -> RuntimeReady:
    """Ensure a local LLM runtime is reachable: Ollama -> auto-start Ollama -> llama-server."""
    probe = probe_fn if probe_fn is not None else _probe_ollama
    which = which_fn if which_fn is not None else shutil.which
    popen = popen_fn if popen_fn is not None else subprocess.Popen

    if probe(ollama_url):
        return RuntimeReady(backend="ollama", base_url=ollama_url)

    ollama_bin = which("ollama")
    if ollama_bin:
        try:
            creationflags = 0
            if os.name == "nt":
                creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0) | getattr(
                    subprocess, "DETACHED_PROCESS", 0
                )
            popen(
                [ollama_bin, "serve"],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                stdin=subprocess.DEVNULL,
                creationflags=creationflags,
            )
            deadline = time.monotonic() + max(0.5, timeout_s)
            while time.monotonic() < deadline:
                if probe(ollama_url):
                    return RuntimeReady(
                        backend="ollama",
                        base_url=ollama_url,
                        started_ollama=True,
                        message=f"Auto-started 'ollama serve' at {ollama_url}.",
                    )
                time.sleep(0.25)
        except OSError:
            pass

    mdir = models_dir if models_dir is not None else (Path.home() / ".butter" / "models")
    gguf = _find_first_gguf(mdir)
    if gguf is not None:
        manager = LlamaServerManager(workspace_root=workspace_root)
        try:
            manager.start(str(gguf))
            return RuntimeReady(
                backend="llama-server",
                base_url=manager.base_url,
                llama_manager=manager,
                message=f"Ollama unavailable; started llama-server with {gguf.name}.",
            )
        except Exception as exc:
            return RuntimeReady(
                backend="none",
                message=f"Ollama unreachable and llama-server fallback failed: {exc}",
            )

    return RuntimeReady(
        backend="none",
        message=(
            f"Cannot reach Ollama at {ollama_url}. "
            "Start Ollama or place a .gguf model in ~/.butter/models for llama-server fallback."
        ),
    )
