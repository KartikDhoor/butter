"""Opt-in sequential Ollama vision fallback for images (Block 13C, Step 22)."""

from __future__ import annotations

import base64
import ctypes
import json
import os
import tomllib
import urllib.error
import urllib.request
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class VisionConfig:
    """Configuration for opt-in Ollama vision model image transcription."""

    enabled: bool = False
    model: str = "qwen2.5vl:3b"
    min_free_ram_mb: int = 4096


def load_vision_config(config_path: Path | None = None) -> VisionConfig:
    """Load ``[attachments]`` vision settings from ``~/.butter/config.toml``."""
    cfg_file = config_path if config_path is not None else (Path.home() / ".butter" / "config.toml")
    if not cfg_file.is_file():
        return VisionConfig()
    try:
        with cfg_file.open("rb") as fh:
            data = tomllib.load(fh)
        att = data.get("attachments")
        if not isinstance(att, dict):
            return VisionConfig()
        model = str(att.get("vision_model") or "qwen2.5vl:3b").strip()
        enabled = bool(att.get("vision_enabled", False))
        min_ram = int(att.get("vision_min_free_ram_mb", 4096))
        return VisionConfig(enabled=enabled, model=model, min_free_ram_mb=max(512, min_ram))
    except (OSError, tomllib.TOMLDecodeError, ValueError, TypeError):
        return VisionConfig()


def get_free_ram_mb() -> int | None:
    """Return approximate free system RAM in MB, or None if unavailable."""
    if os.name == "nt":
        class _MemStatus(ctypes.Structure):
            _fields_ = [
                ("dwLength", ctypes.c_ulong),
                ("dwMemoryLoad", ctypes.c_ulong),
                ("ullTotalPhys", ctypes.c_ulonglong),
                ("ullAvailPhys", ctypes.c_ulonglong),
                ("ullTotalPageFile", ctypes.c_ulonglong),
                ("ullAvailPageFile", ctypes.c_ulonglong),
                ("ullTotalVirtual", ctypes.c_ulonglong),
                ("ullAvailVirtual", ctypes.c_ulonglong),
                ("ullAvailExtendedVirtual", ctypes.c_ulonglong),
            ]

        stat = _MemStatus()
        stat.dwLength = ctypes.sizeof(_MemStatus)
        if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(stat)):
            return int(stat.ullAvailPhys // (1024 * 1024))
        return None
    meminfo = Path("/proc/meminfo")
    if meminfo.is_file():
        for line in meminfo.read_text(encoding="utf-8", errors="ignore").splitlines():
            if line.startswith("MemAvailable:"):
                parts = line.split()
                if len(parts) >= 2 and parts[1].isdigit():
                    return int(parts[1]) // 1024
    return None


def _ollama_chat_simple(
    base_url: str,
    payload: dict[str, object],
    *,
    timeout: float = 30.0,
) -> dict[str, object]:
    url = base_url.rstrip("/") + "/api/chat"
    req = urllib.request.Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return dict(json.loads(resp.read().decode("utf-8")))


def describe_image_with_vision(
    raw_bytes: bytes,
    *,
    coder_model: str | None = None,
    base_url: str = "http://localhost:11434",
    config: VisionConfig | None = None,
) -> tuple[str, tuple[str, ...]]:
    """Sequentially swap coder -> vision -> coder to transcribe an image.

    Returns ``(description_text, warnings)``. Never auto-runs when disabled or
    when free system RAM is below ``min_free_ram_mb``.
    """
    cfg = config or load_vision_config()
    if not cfg.enabled:
        return "", ("Vision model is disabled (enable [attachments] vision_enabled = true).",)

    free_mb = get_free_ram_mb()
    if free_mb is not None and free_mb < cfg.min_free_ram_mb:
        return "", (
            f"Skipped vision model '{cfg.model}': free RAM {free_mb} MB < "
            f"{cfg.min_free_ram_mb} MB threshold.",
        )

    warnings: list[str] = []
    if coder_model:
        try:
            _ollama_chat_simple(
                base_url,
                {"model": coder_model, "messages": [], "keep_alive": 0},
                timeout=10.0,
            )
        except (OSError, urllib.error.URLError, ValueError):
            pass

    b64 = base64.b64encode(raw_bytes).decode("ascii")
    text = ""
    try:
        res = _ollama_chat_simple(
            base_url,
            {
                "model": cfg.model,
                "messages": [
                    {
                        "role": "user",
                        "content": (
                            "Transcribe all visible text and describe key diagrams concisely."
                        ),
                        "images": [b64],
                    }
                ],
                "stream": False,
                "keep_alive": 0,
            },
            timeout=60.0,
        )
        msg = res.get("message")
        if isinstance(msg, dict):
            text = str(msg.get("content") or "").strip()
    except Exception as exc:
        warnings.append(f"Vision model '{cfg.model}' failed: {exc}")

    return text, tuple(warnings)
