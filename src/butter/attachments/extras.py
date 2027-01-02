"""Auto-detection and safe on-demand installation of optional Butter extras."""

from __future__ import annotations

import importlib
import importlib.util
import os
import subprocess
import sys
import threading
from collections.abc import Callable
from typing import Literal

ExtraGroup = Literal["docs", "ocr", "search"]

# Map extra group -> list of (import_module_name, pip_package_name)
_EXTRA_PACKAGES: dict[ExtraGroup, tuple[tuple[str, str], ...]] = {
    "docs": (
        ("pypdf", "pypdf"),
        ("docx", "python-docx"),
        ("openpyxl", "openpyxl"),
        ("pypdfium2", "pypdfium2"),
    ),
    "ocr": (
        ("rapidocr", "rapidocr"),
        ("onnxruntime", "onnxruntime"),
        ("PIL", "pillow"),
    ),
    "search": (("ddgs", "ddgs"),),
}

_INSTALL_LOCK = threading.Lock()
_ATTEMPTED_GROUPS: set[str] = set()


def check_missing_extras() -> dict[ExtraGroup, list[str]]:
    """Return ``{group: [missing_pip_packages]}`` for all optional extras."""
    missing: dict[ExtraGroup, list[str]] = {}
    for group, pairs in _EXTRA_PACKAGES.items():
        grp_missing: list[str] = []
        for mod_name, pip_name in pairs:
            try:
                spec = importlib.util.find_spec(mod_name)
            except (ImportError, ValueError):
                spec = None
            if spec is None:
                grp_missing.append(pip_name)
        missing[group] = grp_missing
    return missing


def _auto_install_allowed(*, force_in_test: bool = False) -> bool:
    if os.environ.get("BUTTER_NO_AUTO_INSTALL") == "1":
        return False
    if not force_in_test and os.environ.get("PYTEST_CURRENT_TEST"):
        return False
    return True


def ensure_extra_installed(
    group: ExtraGroup,
    *,
    offline: bool = False,
    on_progress: Callable[[str], None] | None = None,
    force_in_test: bool = False,
    timeout_s: float = 180.0,
) -> tuple[bool, str]:
    """Ensure optional packages for ``group`` are installed; install via pip if missing."""
    missing = check_missing_extras().get(group, [])
    if not missing:
        return True, f"{group} already installed"
    if offline or not _auto_install_allowed(force_in_test=force_in_test):
        return False, f"Missing {group} packages ({', '.join(missing)}); auto-install skipped."

    with _INSTALL_LOCK:
        # Re-check inside lock
        missing = check_missing_extras().get(group, [])
        if not missing:
            return True, f"{group} already installed"
        if group in _ATTEMPTED_GROUPS:
            return False, f"Auto-install for {group} already attempted this session."
        _ATTEMPTED_GROUPS.add(group)

        if on_progress is not None:
            on_progress(f"Installing missing {group} packages: {', '.join(missing)}...")
        cmd = [sys.executable, "-m", "pip", "install", "--quiet", *missing]
        try:
            proc = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout_s)
        except Exception as exc:
            return False, f"Failed to install {group}: {exc}"
        if proc.returncode != 0:
            err = (proc.stderr or proc.stdout or "pip install failed").strip().splitlines()[-1:]
            detail = err[0] if err else "pip install failed"
            return False, f"Failed to install {group}: {detail}"
        importlib.invalidate_caches()
        return True, f"Installed {group}: {', '.join(missing)}"


def ensure_all_missing_extras(
    *,
    offline: bool = False,
    on_progress: Callable[[str], None] | None = None,
    force_in_test: bool = False,
) -> dict[ExtraGroup, tuple[bool, str]]:
    """Check and install any missing optional extras (docs, ocr, search)."""
    results: dict[ExtraGroup, tuple[bool, str]] = {}
    for group in ("ocr", "docs", "search"):
        grp: ExtraGroup = group
        results[grp] = ensure_extra_installed(
            grp,
            offline=offline,
            on_progress=on_progress,
            force_in_test=force_in_test,
        )
    return results
