"""MCP presets, workspace config management, and top-k tool selection (Block 13H)."""

from __future__ import annotations

import math
import re
import tomllib
from collections import Counter
from pathlib import Path
from typing import Any

import tomli_w

from butter.mcp.config import _VALID_SERVER_NAME

_WORD_RE = re.compile(r"[A-Za-z0-9_]{2,}")

MCP_PRESETS: dict[str, dict[str, Any]] = {
    "searxng": {
        "command": "npx",
        "args": ["-y", "mcp-searxng"],
        "env": ["SEARXNG_URL"],
        "network": True,
        "readonly_tools": ["searxng_web_search"],
        "timeout_seconds": 25.0,
    },
    "fetch": {
        "command": "uvx",
        "args": ["mcp-server-fetch"],
        "network": True,
        "readonly_tools": ["fetch"],
        "timeout_seconds": 25.0,
    },
    "filesystem": {
        "command": "npx",
        "args": ["-y", "@modelcontextprotocol/server-filesystem", "."],
        "network": False,
        "readonly_tools": ["read_file", "list_directory"],
        "timeout_seconds": 15.0,
    },
}


def _mcp_toml_path(workspace_root: Path) -> Path:
    return workspace_root / ".butter" / "mcp.toml"


def _load_mcp_toml(workspace_root: Path) -> dict[str, Any]:
    p = _mcp_toml_path(workspace_root)
    if not p.is_file():
        return {"servers": {}}
    try:
        with p.open("rb") as fh:
            data = tomllib.load(fh)
        if not isinstance(data, dict):
            return {"servers": {}}
        if not isinstance(data.get("servers"), dict):
            data["servers"] = {}
        return data
    except (OSError, tomllib.TOMLDecodeError):
        return {"servers": {}}


def add_mcp_preset(workspace_root: Path, preset_name: str) -> dict[str, Any]:
    """Add a built-in MCP server preset to ``<workspace>/.butter/mcp.toml``."""
    key = preset_name.strip().lower()
    if key not in MCP_PRESETS:
        raise ValueError(
            f"Unknown MCP preset '{preset_name}'. Available: {', '.join(sorted(MCP_PRESETS))}."
        )
    data = _load_mcp_toml(workspace_root)
    servers = dict(data.get("servers") or {})
    servers[key] = dict(MCP_PRESETS[key])
    data["servers"] = servers
    p = _mcp_toml_path(workspace_root)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(tomli_w.dumps(data).encode("utf-8"))
    return {"name": key, "path": str(p), "config": servers[key]}


def remove_mcp_server(workspace_root: Path, name: str) -> bool:
    """Remove a configured MCP server from ``<workspace>/.butter/mcp.toml``."""
    clean = name.strip()
    if not _VALID_SERVER_NAME.match(clean):
        return False
    p = _mcp_toml_path(workspace_root)
    if not p.is_file():
        return False
    data = _load_mcp_toml(workspace_root)
    servers = dict(data.get("servers") or {})
    if clean not in servers:
        return False
    del servers[clean]
    data["servers"] = servers
    p.write_bytes(tomli_w.dumps(data).encode("utf-8"))
    return True


def list_mcp_servers_summary(workspace_root: Path) -> list[dict[str, Any]]:
    """Return configured MCP server summaries from ``.butter/mcp.toml``."""
    data = _load_mcp_toml(workspace_root)
    servers = data.get("servers") or {}
    out: list[dict[str, Any]] = []
    if isinstance(servers, dict):
        for name, cfg in sorted(servers.items()):
            if isinstance(cfg, dict):
                out.append(
                    {
                        "name": name,
                        "command": str(cfg.get("command", "")),
                        "args": list(cfg.get("args", [])),
                        "network": bool(cfg.get("network", False)),
                        "enabled": bool(cfg.get("enabled", True)),
                    }
                )
    return out


def select_top_mcp_tools(
    mcp_tools: list[Any],
    query: str,
    *,
    top_k: int = 3,
) -> list[Any]:
    """Return up to ``top_k`` MCP tools matching ``query`` via BM25; empty if no match."""
    if not mcp_tools or not query.strip():
        return []
    q_terms = [t.lower() for t in _WORD_RE.findall(query)]
    if not q_terms:
        return []

    docs: list[list[str]] = []
    for t in mcp_tools:
        raw = f"{getattr(t, 'name', '')} {getattr(t, 'description_short', '')}"
        docs.append([w.lower() for w in _WORD_RE.findall(raw.replace("__", " ").replace("_", " "))])

    n_docs = len(docs)
    avgdl = sum(len(d) for d in docs) / max(1, n_docs)
    df: Counter[str] = Counter()
    for d in docs:
        df.update(set(d))

    scored: list[tuple[float, int, Any]] = []
    for idx, d in enumerate(docs):
        tf = Counter(d)
        dl = len(d)
        score = 0.0
        for term in q_terms:
            f = tf.get(term, 0)
            if f == 0:
                continue
            idf = math.log((n_docs - df[term] + 0.5) / (df[term] + 0.5) + 1.0)
            denom = f + 1.5 * (0.25 + 0.75 * (dl / max(1.0, avgdl)))
            score += idf * ((f * 2.5) / max(1e-9, denom))
        if score > 0.0:
            scored.append((score, -idx, mcp_tools[idx]))

    scored.sort(key=lambda item: (item[0], item[1]), reverse=True)
    return [item[2] for item in scored[:top_k]]
