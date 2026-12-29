"""Tests for Phase 9 Block A: credentials store, butter auth list, wizard, runtime auto-start."""

from __future__ import annotations

import io
from pathlib import Path
from typing import Any

from butter import cli
from butter.providers.keys import list_auth_statuses, resolve_api_key, save_secret
from butter.providers.runtime_autostart import ensure_local_runtime
from butter.providers.wizard import needs_first_run_wizard, run_first_run_wizard


class _FakeKeyring:
    def __init__(self, *, fail: bool = False) -> None:
        self.fail = fail
        self.store: dict[tuple[str, str], str] = {}

    def set_password(self, service: str, name: str, secret: str) -> None:
        if self.fail:
            raise RuntimeError("keyring unavailable")
        self.store[(service, name)] = secret

    def get_password(self, service: str, name: str) -> str | None:
        if self.fail:
            raise RuntimeError("keyring unavailable")
        return self.store.get((service, name))


def test_save_secret_keyring_and_credentials_fallback(tmp_path: Path) -> None:
    kr = _FakeKeyring()
    dest = save_secret("deepseek", "sk-test-123", global_config_dir=tmp_path, keyring_backend=kr)
    assert "keyring" in dest
    resolved = resolve_api_key("deepseek", env={}, global_config_dir=tmp_path, keyring_backend=kr)
    assert resolved.api_key == "sk-test-123"
    assert resolved.source == "keyring"

    # Fallback to credentials.toml when keyring fails
    kr_fail = _FakeKeyring(fail=True)
    dest2 = save_secret(
        "tavily", "tvly-fallback", global_config_dir=tmp_path, keyring_backend=kr_fail
    )
    assert dest2.endswith("credentials.toml")
    resolved2 = resolve_api_key(
        "tavily", env={}, global_config_dir=tmp_path, keyring_backend=kr_fail
    )
    assert resolved2.api_key == "tvly-fallback"
    assert "credentials.toml" in resolved2.source


def test_list_auth_statuses_and_cli_never_leak_secrets(tmp_path: Path, capsys: Any) -> None:
    kr = _FakeKeyring()
    kr.store[("butter", "gemini")] = "AIzaSuperSecretKeyValue"
    rows = list_auth_statuses(env={}, global_config_dir=tmp_path, keyring_backend=kr)
    by_name = {r["provider"]: r for r in rows}
    assert by_name["ollama"]["status"] == "no key required"
    assert by_name["gemini"]["status"] == "configured"
    assert "AIzaSuperSecretKeyValue" not in str(rows)

    rc = cli.main(["auth", "list"])
    assert rc == 0
    out = capsys.readouterr().out
    assert "ollama" in out
    assert "deepseek" in out
    assert "AIzaSuperSecretKeyValue" not in out


def test_first_run_wizard_local_and_cloud(tmp_path: Path) -> None:
    assert needs_first_run_wizard(tmp_path) is True
    out = io.StringIO()
    answers = iter(["2", "deepseek", "tavily"])
    keys = iter(["sk-ds-999", "tvly-888"])
    res = run_first_run_wizard(
        lambda _p: next(answers),
        lambda _p: next(keys),
        out,
        global_config_dir=tmp_path,
    )
    assert res["provider"] == "deepseek"
    assert res["search_backend"] == "tavily"
    assert needs_first_run_wizard(tmp_path) is False
    assert "sk-ds-999" not in out.getvalue()


def test_ensure_local_runtime_autostarts_ollama(tmp_path: Path) -> None:
    calls = {"n": 0, "popen": 0}

    def probe(_url: str) -> bool:
        calls["n"] += 1
        return calls["n"] >= 2

    def fake_popen(*_args: Any, **_kwargs: Any) -> Any:
        calls["popen"] += 1
        return None

    rt = ensure_local_runtime(
        "http://127.0.0.1:11434",
        tmp_path,
        timeout_s=2.0,
        probe_fn=probe,
        which_fn=lambda _name: "ollama",
        popen_fn=fake_popen,
    )
    assert rt.backend == "ollama"
    assert rt.started_ollama is True
    assert calls["popen"] == 1


def test_ensure_local_runtime_returns_none_when_missing(tmp_path: Path) -> None:
    rt = ensure_local_runtime(
        "http://127.0.0.1:11434",
        tmp_path,
        models_dir=tmp_path / "empty_models",
        probe_fn=lambda _u: False,
        which_fn=lambda _n: None,
    )
    assert rt.backend == "none"
    assert "Cannot reach Ollama" in rt.message
