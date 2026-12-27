"""MCP search server policy: pinning, URL checks, dedup, consent (Session 8.22)."""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Mapping, Sequence
from datetime import date
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from butter.tools.net_guard import blocked_url_reason

_PINNED_VERSION_RE = re.compile(r"@\d+\.\d+\.\d+(?:[-+][\w.-]+)?$")


def normalize_mcp_tool_name(server_name: str, remote_name: str) -> str:
    """Map hyphenated MCP tool names to reversible `snake_case` Butter names."""
    clean_server = server_name.strip().replace("-", "_")
    clean_remote = remote_name.strip().replace("-", "_")
    return f"{clean_server}__{clean_remote}"


def check_npx_pinned(command: str, args: Sequence[str]) -> tuple[bool, str]:
    """Return `(True, "")` when `npx`/`uvx` commands pin an explicit `pkg@x.y.z`."""
    cmd = Path(command.strip()).name.lower()
    if cmd not in ("npx", "npx.cmd", "uvx", "uvx.exe"):
        return True, ""
    pkgs = [a.strip() for a in args if a.strip() and not a.strip().startswith("-")]
    if not pkgs:
        return False, f"{cmd} command is missing a pinned package@x.y.z argument."
    pkg = pkgs[0]
    if pkg.endswith("@latest") or not _PINNED_VERSION_RE.search(pkg):
        return False, (
            f"Unpinned {cmd} package '{pkg}'; pin an explicit version (pkg@x.y.z)."
        )
    return True, ""


def validate_mcp_url_args(
    url_args: Sequence[str], args: Mapping[str, Any]
) -> str | None:
    """Validate URL-bearing MCP arguments against the private-address/scheme guard.

    Returns an error string if any URL argument targets loopback, private,
    link-local, or non-http(s) schemes; returns None when safe.
    """
    for field in url_args:
        raw = args.get(field)
        if raw is None:
            continue
        if not isinstance(raw, str) or not raw.strip():
            return f"MCP URL argument '{field}' must be a non-empty http(s) URL."
        parsed = urlsplit(raw.strip())
        if parsed.scheme.lower() not in ("http", "https"):
            return f"MCP URL argument '{field}' must use http or https."
        reason = blocked_url_reason(raw.strip())
        if reason is not None:
            return f"MCP URL argument '{field}' refused: {reason}"
    return None


def verify_local_entry_sha256(
    entry_path: str | Path, expected_sha256: str
) -> tuple[bool, str]:
    """Verify SHA-256 of a local MCP server entry file (e.g. `dist/index.js`)."""
    expected = expected_sha256.strip().lower()
    if not expected:
        return True, ""
    target = Path(entry_path)
    if not target.is_file():
        return False, f"MCP local entry '{target}' does not exist."
    actual = hashlib.sha256(target.read_bytes()).hexdigest().lower()
    if actual != expected:
        return (
            False,
            f"MCP local entry SHA-256 mismatch for '{target}': "
            f"expected {expected[:12]}, got {actual[:12]}.",
        )
    return True, ""


def dedup_search_tools(
    native_search_enabled: bool,
    mcp_tools: Sequence[Any],
    *,
    prefer_mcp: bool = False,
) -> tuple[bool, list[Any], list[str]]:
    """Deduplicate native `web_search` vs MCP tools tagged `web_search`.

    Returns `(keep_native, kept_mcp_tools, hidden_names)`.
    """
    kept: list[Any] = []
    hidden: list[str] = []
    keep_native = native_search_enabled

    has_mcp_search = any(
        "web_search" in getattr(t, "capabilities", ()) for t in mcp_tools
    )
    if native_search_enabled and has_mcp_search and prefer_mcp:
        keep_native = False
        hidden.append("web_search")

    for tool in mcp_tools:
        caps = getattr(tool, "capabilities", ())
        if native_search_enabled and not prefer_mcp and "web_search" in caps:
            hidden.append(str(getattr(tool, "name", "mcp_search")))
            continue
        kept.append(tool)
    return keep_native, kept, hidden


def hosted_mcp_consent_path(workspace_root: Path) -> Path:
    """Return `.butter/mcp-consent.json` under `workspace_root`."""
    return Path(workspace_root) / ".butter" / "mcp-consent.json"


def has_hosted_mcp_consent(workspace_root: Path, server_name: str) -> bool:
    """Return True if the user consented to hosted MCP server `server_name`."""
    path = hosted_mcp_consent_path(workspace_root)
    if not path.is_file():
        return False
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return False
    if not isinstance(data, dict):
        return False
    entry = data.get(server_name)
    return isinstance(entry, dict) and bool(entry.get("granted", False))


def grant_hosted_mcp_consent(
    workspace_root: Path, server_name: str, url: str
) -> Path:
    """Record explicit https-only consent for a hosted MCP server."""
    parsed = urlsplit(url.strip())
    if parsed.scheme.lower() != "https":
        raise ValueError(
            f"Hosted MCP server '{server_name}' must use https (got {parsed.scheme!r})."
        )
    path = hosted_mcp_consent_path(workspace_root)
    path.parent.mkdir(parents=True, exist_ok=True)
    existing: dict[str, Any] = {}
    if path.is_file():
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                existing = raw
        except (OSError, json.JSONDecodeError):
            pass
    existing[server_name] = {
        "granted": True,
        "url": url.strip(),
        "granted_on": date.today().isoformat(),
    }
    path.write_text(json.dumps(existing, indent=2), encoding="utf-8")
    return path
