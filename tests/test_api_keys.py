"""Tests for API key lookup (env, keyring, config) and masking (Session 3.10)."""

from __future__ import annotations

import json
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from butter import cli as cli_mod
from butter.config import ButterConfig, LoadedConfig, format_config_table
from butter.providers import ResolvedKey, resolve_api_key


def test_resolve_api_key_order_env_keyring_config(tmp_path: Path) -> None:
    """Lookup order is env var, then OS keyring, then ~/.butter/config.toml."""
    g_dir = tmp_path / "global"
    g_dir.mkdir()
    (g_dir / "config.toml").write_text(
        '[providers.openai]\napi_key = "config-key-value"\n', encoding="utf-8"
    )

    class _FakeKeyring:
        def __init__(self, value: str | None) -> None:
            self.value = value

        def get_password(self, service: str, username: str) -> str | None:
            assert service == "butter"
            assert username == "openai"
            return self.value

    # env wins over keyring and config
    res = resolve_api_key(
        "openai",
        env={"OPENAI_API_KEY": "env-key-value"},
        global_config_dir=g_dir,
        keyring_backend=_FakeKeyring("keyring-key-value"),
    )
    assert res.api_key == "env-key-value"
    assert res.source == "env (OPENAI_API_KEY)"
    assert res.warning is None

    # keyring wins over config
    res = resolve_api_key(
        "openai",
        env={},
        global_config_dir=g_dir,
        keyring_backend=_FakeKeyring("keyring-key-value"),
    )
    assert res.api_key == "keyring-key-value"
    assert res.source == "keyring"

    # config is last and warns least-secure
    res = resolve_api_key(
        "openai",
        env={},
        global_config_dir=g_dir,
        keyring_backend=_FakeKeyring(None),
    )
    assert res.api_key == "config-key-value"
    assert res.source.startswith("config (")
    assert res.warning is not None and "least-secure" in res.warning

    # missing
    res = resolve_api_key(
        "openai",
        env={},
        global_config_dir=tmp_path / "empty",
        keyring_backend=_FakeKeyring(None),
    )
    assert res.api_key is None
    assert res.source == "missing"


def test_resolve_api_key_uses_configured_env_and_handles_keyring_error(
    tmp_path: Path,
) -> None:
    """A config `api_key_env` name is honored; keyring exceptions fall through."""
    g_dir = tmp_path / "global"
    g_dir.mkdir()
    (g_dir / "config.toml").write_text(
        '[providers.gemini]\napi_key_env = "MY_CUSTOM_GEMINI_KEY"\n', encoding="utf-8"
    )

    class _BrokenKeyring:
        def get_password(self, service: str, username: str) -> str | None:
            raise RuntimeError("keyring locked")

    res = resolve_api_key(
        "gemini",
        env={"GEMINI_API_KEY": "ignored", "MY_CUSTOM_GEMINI_KEY": "custom-env-key"},
        global_config_dir=g_dir,
        keyring_backend=_BrokenKeyring(),
    )
    assert res.api_key == "custom-env-key"
    assert res.source == "env (MY_CUSTOM_GEMINI_KEY)"

    res_missing = resolve_api_key(
        "gemini", env={}, global_config_dir=g_dir, keyring_backend=_BrokenKeyring()
    )
    assert res_missing.api_key is None


class _FakeStreamClient:
    """Mimics openai.OpenAI() streaming client for CLI key-masking tests."""

    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []
        self._turn = 0
        self.chat = SimpleNamespace(completions=SimpleNamespace(create=self._create))

    def _create(self, **kwargs: Any) -> Any:
        self.calls.append(kwargs)
        self._turn += 1
        if self._turn == 1:
            secret_path = f"{PLANTED_KEY}.txt"
            chunks = [
                SimpleNamespace(
                    choices=[
                        SimpleNamespace(
                            delta=SimpleNamespace(
                                content=None,
                                tool_calls=[
                                    SimpleNamespace(
                                        index=0,
                                        id="call_1",
                                        function=SimpleNamespace(
                                            name="read_file",
                                            arguments=json.dumps({"path": secret_path}),
                                        ),
                                    )
                                ],
                            ),
                            finish_reason="tool_calls",
                        )
                    ],
                    usage=None,
                )
            ]
        else:
            chunks = [
                SimpleNamespace(
                    choices=[
                        SimpleNamespace(
                            delta=SimpleNamespace(content="done", tool_calls=None),
                            finish_reason="stop",
                        )
                    ],
                    usage=SimpleNamespace(prompt_tokens=10, completion_tokens=1, total_tokens=11),
                )
            ]
        return iter(chunks)


PLANTED_KEY = "plain-secret-xyz-4242"


def _install_fake_openai(monkeypatch: pytest.MonkeyPatch) -> list[dict[str, Any]]:
    """Patch OpenAICompatProvider's OpenAI constructor; return captured kwargs."""
    import butter.providers.openai_compat as oc

    captured: list[dict[str, Any]] = []

    def _factory(**kwargs: Any) -> _FakeStreamClient:
        captured.append(kwargs)
        return _FakeStreamClient()

    monkeypatch.setattr(oc, "OpenAI", _factory)
    return captured


def _grep_logs(workspace: Path, needle: str) -> bool:
    log_dir = workspace / ".butter" / "log"
    for path in log_dir.glob("*"):
        if path.is_file() and needle in path.read_text(encoding="utf-8", errors="ignore"):
            return True
    return False


def test_cli_main_env_key_never_appears_in_config_logs_or_verbose(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Env key works through cli.main() and is masked in --verbose, /config, and logs."""
    captured = _install_fake_openai(monkeypatch)
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("USERPROFILE", str(tmp_path / "home"))
    monkeypatch.setenv("OPENAI_API_KEY", PLANTED_KEY)

    inputs = iter(["/config", "read the file", "exit"])
    monkeypatch.setattr("builtins.input", lambda _prompt="": next(inputs))
    rc = cli_mod.main(
        [
            "--workspace",
            str(tmp_path / "ws"),
            "--provider",
            "openai",
            "--base-url",
            "http://127.0.0.1:11434/v1",
            "--verbose",
            "--model",
            "qwen2.5-coder:3b",
            "chat",
        ]
    )
    assert rc == 0
    assert captured and captured[0]["api_key"] == PLANTED_KEY
    out = capsys.readouterr()
    combined = out.out + out.err
    assert "[verbose] raw tool call:" in combined
    assert PLANTED_KEY not in combined
    assert "***REDACTED***" in combined
    assert not _grep_logs(tmp_path / "ws", PLANTED_KEY)


def test_cli_main_keyring_key_never_leaks(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Keyring key is used through cli.main() and never printed or logged."""
    captured = _install_fake_openai(monkeypatch)
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("USERPROFILE", str(tmp_path / "home"))
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.setitem(
        sys.modules,
        "keyring",
        SimpleNamespace(get_password=lambda service, username: PLANTED_KEY),
    )

    inputs = iter(["/config", "read the file", "exit"])
    monkeypatch.setattr("builtins.input", lambda _prompt="": next(inputs))
    rc = cli_mod.main(
        [
            "--workspace",
            str(tmp_path / "ws"),
            "--provider",
            "openai",
            "--base-url",
            "http://127.0.0.1:11434/v1",
            "--verbose",
            "chat",
        ]
    )
    assert rc == 0
    assert captured and captured[0]["api_key"] == PLANTED_KEY
    out = capsys.readouterr()
    combined = out.out + out.err
    assert PLANTED_KEY not in combined
    assert not _grep_logs(tmp_path / "ws", PLANTED_KEY)


def test_cli_main_config_key_warns_and_never_leaks(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Config-file key triggers a least-secure warning and is masked everywhere."""
    captured = _install_fake_openai(monkeypatch)
    home = tmp_path / "home"
    (home / ".butter").mkdir(parents=True)
    (home / ".butter" / "config.toml").write_text(
        f'[providers.openai]\napi_key = "{PLANTED_KEY}"\n', encoding="utf-8"
    )
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.setitem(sys.modules, "keyring", SimpleNamespace(get_password=lambda *_: None))

    inputs = iter(["/config", "read the file", "exit"])
    monkeypatch.setattr("builtins.input", lambda _prompt="": next(inputs))
    rc = cli_mod.main(
        [
            "--workspace",
            str(tmp_path / "ws"),
            "--provider",
            "openai",
            "--base-url",
            "http://127.0.0.1:11434/v1",
            "--verbose",
            "chat",
        ]
    )
    assert rc == 0
    assert captured and captured[0]["api_key"] == PLANTED_KEY
    out = capsys.readouterr()
    combined = out.out + out.err
    assert "least-secure" in combined
    assert PLANTED_KEY not in combined
    assert not _grep_logs(tmp_path / "ws", PLANTED_KEY)


def test_cli_main_error_text_with_key_and_bearer_is_masked(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Provider error text echoing the key or a Bearer token never reaches output or logs."""
    import httpx
    from openai import AuthenticationError

    import butter.providers.openai_compat as oc

    bearer_secret = "auth-secret-token-987654321"
    ws = tmp_path / "ws"

    class _ErrorClient:
        def __init__(self) -> None:
            self.turn = 0
            self.chat = SimpleNamespace(completions=SimpleNamespace(create=self._create))

        def _create(self, **_kwargs: Any) -> Any:
            self.turn += 1
            if self.turn == 1:
                chunks = [
                    SimpleNamespace(
                        choices=[
                            SimpleNamespace(
                                delta=SimpleNamespace(
                                    content=None,
                                    tool_calls=[
                                        SimpleNamespace(
                                            index=0,
                                            id="call_1",
                                            function=SimpleNamespace(
                                                name="read_file",
                                                arguments=json.dumps(
                                                    {"path": f"{PLANTED_KEY}.txt"}
                                                ),
                                            ),
                                        )
                                    ],
                                ),
                                finish_reason="tool_calls",
                            )
                        ],
                        usage=None,
                    )
                ]
                return iter(chunks)
            request = httpx.Request("POST", "http://127.0.0.1:11434/v1/chat/completions")
            raise AuthenticationError(
                f"401 unauthorized for key {PLANTED_KEY}; "
                f"Authorization: Bearer {bearer_secret}",
                response=httpx.Response(401, request=request),
                body=None,
            )

    monkeypatch.setattr(oc, "OpenAI", lambda **_kw: _ErrorClient())
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("USERPROFILE", str(tmp_path / "home"))
    monkeypatch.setenv("OPENAI_API_KEY", PLANTED_KEY)

    rc = cli_mod.main(
        [
            "--workspace",
            str(ws),
            "--provider",
            "openai",
            "--base-url",
            "http://127.0.0.1:11434/v1",
            "--model",
            "qwen2.5-coder:3b",
            "--verbose",
            "read the file",
        ]
    )
    assert rc == 1
    out = capsys.readouterr()
    combined = out.out + out.err
    assert "***REDACTED***" in combined
    assert PLANTED_KEY not in combined
    assert bearer_secret not in combined
    log_dir = ws / ".butter" / "log"
    log_files = [p for p in log_dir.glob("*") if p.is_file()]
    assert log_files
    for path in log_files:
        content = path.read_text(encoding="utf-8", errors="ignore")
        assert PLANTED_KEY not in content
        assert bearer_secret not in content


def test_format_config_table_masks_key_like_values() -> None:
    """The config display masks any key-like value before printing."""
    loaded = LoadedConfig(
        config=ButterConfig(model="sk-abcdefgh12345678"),
        sources={"model": "flag"},
    )
    table = format_config_table(loaded)
    assert "sk-abcdefgh12345678" not in table
    assert "***REDACTED***" in table


def test_resolved_key_dataclass_exposes_source() -> None:
    """ResolvedKey is an immutable result carrying provider, key, source, warning."""
    resolved = ResolvedKey(provider="openai", api_key="k", source="env (X)")
    assert resolved.api_key == "k"
    assert resolved.warning is None
