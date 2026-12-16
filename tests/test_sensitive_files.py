"""Tests for sensitive-file blocking, special prompts, and search exclusion (Session 2.8)."""

from __future__ import annotations

import io
from pathlib import Path
from typing import Any

import pytest

from butter.core import Risk
from butter.permissions import (
    NeedsAsk,
    PermissionEngine,
    WorkspaceGuard,
    is_sensitive_path,
    prompt_user_permission,
)
from butter.tools import (
    BackupStore,
    EditFileTool,
    ToolExecutor,
    WriteFileTool,
    create_default_registry,
)


@pytest.mark.parametrize(
    "path_str",
    [
        ".env",
        "./.env",
        "sub/../.env",
        ".env/.",
        ".env.local",
        "certs/server.pem",
        "keys/private.key",
        "certs/client.p12",
        "certs/client.pfx",
        ".ssh/id_rsa",
        ".ssh/id_rsa.pub",
        ".ssh/id_ed25519",
        ".ssh/id_ecdsa",
        ".git/config",
        "repo/.git/config",
        ".butter/config.toml",
        ".npmrc",
        ".pypirc",
        ".netrc",
    ],
)
def test_is_sensitive_path_matches_all_protected_patterns(path_str: str) -> None:
    assert is_sensitive_path(path_str) is True


@pytest.mark.parametrize("mode", ["ask", "plan", "trusted", "locked"])
def test_reading_env_forces_warning_prompt_without_always_option(
    tmp_path: Path, mode: str
) -> None:
    """Done when: Reading .env forces a warning even though reads are auto-allowed."""
    guard = WorkspaceGuard(tmp_path)
    (tmp_path / ".env").write_text("SECRET_KEY=super-secret-value\n", encoding="utf-8")

    registry = create_default_registry(guard=guard)
    engine = PermissionEngine(mode=mode)  # type: ignore[arg-type]

    seen_asks: list[NeedsAsk] = []
    out = io.StringIO()

    def prompt_fn(ask: NeedsAsk) -> Any:
        seen_asks.append(ask)
        return prompt_user_permission(ask, input_fn=lambda _: "n", output=out)

    executor = ToolExecutor(registry=registry, policy=engine, guard=guard, prompt_fn=prompt_fn)
    res = executor.run("read_file", {"path": ".env"})

    assert res.ok is False
    assert "super-secret-value" not in res.output
    assert len(seen_asks) == 1
    assert seen_asks[0].risk == Risk.READ
    assert seen_asks[0].warning is not None
    assert ".env" in seen_asks[0].warning
    assert "a" not in seen_asks[0].options
    text = out.getvalue()
    assert "[y] allow once" in text
    assert "[n] deny" in text
    assert "[x] deny and stop" in text
    assert "[a] always allow" not in text


def test_explicit_override_allows_once_without_persisting_grant(tmp_path: Path) -> None:
    guard = WorkspaceGuard(tmp_path)
    (tmp_path / ".env").write_text("TOKEN=abc123\n", encoding="utf-8")
    registry = create_default_registry(guard=guard)
    engine = PermissionEngine(mode="ask")

    choices = iter(["y", "n"])
    asks: list[NeedsAsk] = []

    def prompt_fn(ask: NeedsAsk) -> Any:
        asks.append(ask)
        return next(choices)

    executor = ToolExecutor(registry=registry, policy=engine, guard=guard, prompt_fn=prompt_fn)

    # First read approved once -> succeeds
    r1 = executor.run("read_file", {"path": ".env"})
    assert r1.ok is True
    assert "TOKEN=abc123" in r1.output

    # Second read MUST prompt again (no grant persisted)
    r2 = executor.run("read_file", {"path": ".env"})
    assert r2.ok is False
    assert len(asks) == 2


def test_write_and_edit_sensitive_file_forced_prompt_in_trusted_mode(tmp_path: Path) -> None:
    guard = WorkspaceGuard(tmp_path)
    env_file = tmp_path / ".env"
    env_file.write_text("KEY=1\n", encoding="utf-8")

    backup_store = BackupStore(workspace_root=tmp_path, session_id="sens_write")
    registry = create_default_registry(guard=guard)
    registry.register(WriteFileTool(guard=guard, backup_store=backup_store))
    registry.register(EditFileTool(guard=guard, backup_store=backup_store))

    seen: list[NeedsAsk] = []

    def prompt_fn(ask: NeedsAsk) -> Any:
        seen.append(ask)
        return "n"

    executor = ToolExecutor(
        registry=registry,
        policy=PermissionEngine(mode="trusted"),
        guard=guard,
        prompt_fn=prompt_fn,
    )

    rw = executor.run("write_file", {"path": ".env", "content": "KEY=2\n"})
    re_ = executor.run("edit_file", {"path": ".env", "old_text": "KEY=1", "new_text": "KEY=2"})

    assert rw.ok is False
    assert re_.ok is False
    assert len(seen) == 2
    assert all("a" not in a.options for a in seen)
    assert env_file.read_text(encoding="utf-8") == "KEY=1\n"
    assert len(backup_store.list_entries()) == 0


def test_search_files_skips_sensitive_files_in_directory_scan(tmp_path: Path) -> None:
    guard = WorkspaceGuard(tmp_path)
    (tmp_path / ".env").write_text("FINDME=secret_env\n", encoding="utf-8")
    (tmp_path / "server.pem").write_text("FINDME=secret_pem\n", encoding="utf-8")
    (tmp_path / "app.py").write_text("FINDME = 'public_code'\n", encoding="utf-8")

    registry = create_default_registry(guard=guard)
    asks: list[NeedsAsk] = []
    executor = ToolExecutor(
        registry=registry,
        policy=PermissionEngine(mode="ask"),
        guard=guard,
        prompt_fn=lambda ask: (asks.append(ask) or "n"),  # type: ignore[func-returns-value]
    )

    # Directory-wide search auto-allows, but skips .env and server.pem
    res_dir = executor.run("search_files", {"path": ".", "pattern": "FINDME"})
    assert res_dir.ok is True
    assert "app.py" in res_dir.output
    assert ".env" not in res_dir.output
    assert "server.pem" not in res_dir.output
    assert len(asks) == 0

    # Explicit search targeting .env forces the special sensitive-file prompt
    res_env = executor.run("search_files", {"path": ".env", "pattern": "FINDME"})
    assert res_env.ok is False
    assert len(asks) == 1
    assert asks[0].warning is not None
