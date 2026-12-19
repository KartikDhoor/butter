"""Tests for centralized friendly error table and classification (Session 4.11)."""

from __future__ import annotations

import json
import tomllib
from pathlib import Path

import pytest

from butter.errors import (
    ERROR_TABLE,
    ErrorSpec,
    classify,
    format_tool_error,
    format_user_error,
    get_exit_code,
)
from butter.providers.base import (
    AuthError,
    ContextOverflow,
    ModelNotFound,
    ProviderUnavailable,
    RateLimited,
)
from butter.providers.ollama import OllamaConnectionError, OllamaModelNotFoundError
from butter.session.store import SessionCorruptionError
from butter.tools.registry import ToolNotFoundError
from butter.tools.validator import SchemaValidationError


def _toml_error() -> tomllib.TOMLDecodeError:
    try:
        tomllib.loads("[broken")
    except tomllib.TOMLDecodeError as exc:
        return exc
    raise AssertionError("unreachable")


def _json_error() -> json.JSONDecodeError:
    try:
        json.loads("{bad")
    except json.JSONDecodeError as exc:
        return exc
    raise AssertionError("unreachable")


_CASES: list[tuple[str, BaseException | str, int, str | None]] = [
    (
        "ollama_not_running",
        OllamaConnectionError("Cannot reach Ollama at http://localhost:11434"),
        1,
        None,
    ),
    (
        "model_not_installed",
        OllamaModelNotFoundError("Model 'qwen2.5-coder:99b' is not installed."),
        1,
        None,
    ),
    (
        "model_loading_slowly",
        ProviderUnavailable("Model loading slowly on GPU"),
        1,
        None,
    ),
    (
        "context_too_large",
        ContextOverflow("Context window exceeded"),
        1,
        None,
    ),
    (
        "malformed_tool_call",
        RuntimeError("Malformed tool call from model"),
        1,
        None,
    ),
    (
        "api_key_invalid",
        AuthError("Authentication failed with key sk-secret-1234567890"),
        1,
        None,
    ),
    (
        "api_rate_limit",
        RateLimited("Rate limited (429)"),
        1,
        None,
    ),
    (
        "path_outside_workspace",
        RuntimeError("Path confinement escape blocked: ../secret.txt"),
        1,
        None,
    ),
    (
        "command_denied_by_denylist",
        RuntimeError("Command blocked by denylist"),
        1,
        None,
    ),
    (
        "provider_unavailable",
        ProviderUnavailable("Cannot reach OpenAI-compatible endpoint http://127.0.0.1:59999/v1"),
        1,
        None,
    ),
    (
        "provider_timeout",
        ProviderUnavailable("Request timed out after 120s"),
        1,
        None,
    ),
    (
        "offline_refusal",
        RuntimeError("Network tool 'web_search' is disabled in this session (--offline/--no-web)."),
        2,
        None,
    ),
    (
        "invalid_config",
        _toml_error(),
        2,
        "config",
    ),
    (
        "corrupt_session",
        SessionCorruptionError("Corrupt session file"),
        1,
        None,
    ),
    (
        "permission_denied",
        PermissionError("Permission denied for tool write_file"),
        1,
        None,
    ),
    (
        "file_not_found",
        FileNotFoundError("File not found: missing.py"),
        1,
        None,
    ),
    (
        "tool_argument_error",
        SchemaValidationError("Schema validation error for tool read_file"),
        1,
        None,
    ),
    (
        "unknown_slash_command",
        "Unknown command '/bogus'",
        1,
        None,
    ),
    (
        "keyboard_interrupt",
        KeyboardInterrupt(),
        130,
        None,
    ),
    (
        "unexpected_error",
        RuntimeError("Something unusual broke"),
        1,
        None,
    ),
]


def test_error_table_covers_all_required_classes() -> None:
    """Every required Part 2 Section 17 and 4.11 error class exists in ERROR_TABLE."""
    expected_kinds = {case[0] for case in _CASES}
    assert expected_kinds.issubset(ERROR_TABLE.keys())
    for kind, spec in ERROR_TABLE.items():
        assert isinstance(spec, ErrorSpec)
        assert spec.kind == kind
        assert spec.exit_code in (0, 1, 2, 130)
        assert 1 <= len(spec.user_message.splitlines()) <= 3
        assert spec.tool_message.strip()


@pytest.mark.parametrize(("expected_kind", "err", "expected_code", "ctx"), _CASES)
def test_classify_format_and_exit_code_table_driven(
    expected_kind: str,
    err: BaseException | str,
    expected_code: int,
    ctx: str | None,
) -> None:
    """Table-driven verification of classify, format_user_error, format_tool_error, exit codes."""
    kind = classify(err, context=ctx)
    assert kind == expected_kind
    assert get_exit_code(err, context=ctx) == expected_code

    user_msg = format_user_error(err, context=ctx)
    tool_msg = format_tool_error(err, context=ctx)
    assert 1 <= len(user_msg.splitlines()) <= 3
    assert "Traceback (most recent call last):" not in user_msg
    assert "sk-secret-1234567890" not in user_msg
    assert "sk-secret-1234567890" not in tool_msg
    assert tool_msg.strip()


def test_config_json_and_value_errors_classify_as_invalid_config() -> None:
    """JSONDecodeError and config ValueError classify as invalid_config with exit code 2."""
    assert classify(_json_error(), context="config") == "invalid_config"
    assert classify(
        ValueError("Invalid boolean value for 'offline': 'maybe'"), context="config"
    ) == "invalid_config"
    assert get_exit_code(ValueError("bad"), context="config") == 2


def test_tool_not_found_and_model_not_found_classify() -> None:
    """ToolNotFoundError and ModelNotFound map to their expected error classes."""
    assert classify(ToolNotFoundError("Unknown tool 'foo'")) == "tool_argument_error"
    assert classify(ModelNotFound("Model 'x' not found")) == "model_not_installed"


def test_sanitize_masks_secrets_strips_tracebacks_and_external_paths(tmp_path: Path) -> None:
    """External absolute paths are reduced to base names and tracebacks/secrets are stripped."""
    secret = "AIzaSyFakeKey1234567890"
    raw = (
        f"Failed loading C:\\Users\\Laptop\\secret\\config.toml with key={secret}\n"
        "Traceback (most recent call last):\n"
        '  File "x.py", line 1, in <module>\n'
        "    boom()\n"
    )
    formatted = format_user_error(raw, kind="invalid_config", workspace_root=tmp_path)
    assert secret not in formatted
    assert "***REDACTED***" in formatted
    assert "C:\\Users\\Laptop\\secret" not in formatted
    assert "config.toml" in formatted
    assert "Traceback" not in formatted


def test_main_catch_all_logs_traceback_hides_by_default_and_shows_with_verbose(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """cli.main catch-all prints friendly error, logs traceback, and shows it with --verbose."""
    from butter import cli as cli_mod

    secret = "sk-fake-exception-key-9999"

    def _boom(**_kwargs: object) -> object:
        raise RuntimeError(f"boom with key {secret}")

    monkeypatch.setattr(cli_mod, "build_agent", _boom)

    rc = cli_mod.main(["--workspace", str(tmp_path), "hello"])
    assert rc == 1
    captured = capsys.readouterr()
    assert secret not in captured.err
    assert "***REDACTED***" in captured.err
    assert "Traceback (most recent call last):" not in captured.err
    assert "Log:" in captured.err

    audit_files = list((tmp_path / ".butter").rglob("*.jsonl"))
    assert audit_files, "Expected audit log file to be created lazily on error"
    log_text = audit_files[0].read_text(encoding="utf-8")
    assert "cli_error" in log_text
    assert "Traceback (most recent call last):" in log_text
    assert secret not in log_text

    rc_verbose = cli_mod.main(["--workspace", str(tmp_path), "--verbose", "hello"])
    assert rc_verbose == 1
    captured_v = capsys.readouterr()
    assert "Traceback (most recent call last):" in captured_v.err
    assert secret not in captured_v.err


def test_main_invalid_config_returns_exit_2_with_friendly_message(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Invalid TOML or invalid config value exits with 2 and a friendly message."""
    from butter import cli as cli_mod

    cfg_dir = tmp_path / ".butter"
    cfg_dir.mkdir(parents=True, exist_ok=True)
    (cfg_dir / "config.toml").write_text("[broken", encoding="utf-8")

    rc = cli_mod.main(["--workspace", str(tmp_path), "hello"])
    assert rc == 2
    err = capsys.readouterr().err
    assert "Traceback" not in err
    assert "Error:" in err

    (cfg_dir / "config.toml").write_text('offline = "maybe"\n', encoding="utf-8")
    rc2 = cli_mod.main(["--workspace", str(tmp_path), "hello"])
    assert rc2 == 2
    err2 = capsys.readouterr().err
    assert "Invalid boolean value" in err2 or "Configuration is invalid" in err2


def test_unknown_slash_command_and_bare_rule_do_not_call_provider(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Unknown /commands and bare /rule print friendly text and never call provider.chat."""
    from butter import cli as cli_mod
    from butter.providers.fake import FakeProvider

    fake = FakeProvider(responses=[])
    orig_build = cli_mod.build_agent

    def _build(**kwargs: object) -> object:
        kwargs["provider"] = fake
        return orig_build(**kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(cli_mod, "build_agent", _build)
    inputs = iter(["/bogus", "/rule", "/help", "exit"])
    monkeypatch.setattr("builtins.input", lambda _prompt="": next(inputs))

    rc = cli_mod.main(["--workspace", str(tmp_path), "--new", "chat"])
    assert rc == 0
    out = capsys.readouterr().out
    assert "Unknown command '/bogus'" in out
    assert "/help" in out
    assert "Usage: /rule <instruction text>" in out
    assert fake.recorded_calls == []


def test_private_address_refusal_includes_url_in_engine_and_fetch_url(tmp_path: Path) -> None:
    """Private-address refusal appends '; Butter cannot fetch <url>' in engine and fetch_url."""
    from butter.permissions.engine import PermissionContext, PermissionEngine
    from butter.tools.base import Risk
    from butter.tools.fetch_url import FetchUrlTool

    class _DummyNetworkTool:
        name = "fetch_url"
        risk = Risk.NETWORK

    engine = PermissionEngine(mode="ask")
    target_url = "http://localhost:8000"
    decision = engine.decide(
        _DummyNetworkTool(),
        {"url": target_url},
        PermissionContext(),
    )
    assert not decision.allowed
    assert "Blocked address" in decision.reason
    assert f"; Butter cannot fetch {target_url}" in decision.reason

    decision_ctx = engine.decide(
        _DummyNetworkTool(),
        {"url": "http://169.254.169.254/latest"},
        PermissionContext(blocked_address="refused: private or local address"),
    )
    assert not decision_ctx.allowed
    assert "Blocked address" in decision_ctx.reason
    assert "; Butter cannot fetch http://169.254.169.254/latest" in decision_ctx.reason

    tool = FetchUrlTool()
    res = tool.execute({"url": "http://169.254.169.254/"})
    assert not res.ok
    assert "refused: private or local address" in res.output
    assert "; Butter cannot fetch http://169.254.169.254/" in res.output
    assert "try another" not in res.output.lower()


def test_provider_unavailable_does_not_mention_smaller_model() -> None:
    """Connection/timeout errors must not suggest switching to a smaller model."""
    unavail = format_user_error(
        ProviderUnavailable("Cannot reach OpenAI-compatible endpoint http://127.0.0.1:59999/v1")
    )
    timeout_msg = format_user_error(ProviderUnavailable("Request timed out after 120s"))
    assert "smaller model" not in unavail.lower()
    assert "smaller model" not in timeout_msg.lower()
    assert "running" in unavail.lower()
    assert "smaller model" in format_user_error("context_too_large").lower()


def test_gemini_400_invalid_key_maps_to_auth_error_and_masks_key() -> None:
    """Gemini-style 400 list body with invalid API key maps to AuthError and masks the key."""
    import httpx
    from openai import OpenAI

    from butter.core import Message
    from butter.providers.openai_compat import OpenAICompatProvider

    fake_key = "AIzaSyFakeTransportTestKey12345"

    def _handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            status_code=400,
            json=[
                {
                    "error": {
                        "code": 400,
                        "message": f"Please pass a valid API key ({fake_key})",
                        "status": "INVALID_ARGUMENT",
                    }
                }
            ],
            request=request,
        )

    client = OpenAI(
        base_url="https://generativelanguage.googleapis.com/v1beta/openai",
        api_key=fake_key,
        http_client=httpx.Client(transport=httpx.MockTransport(_handler)),
    )
    provider = OpenAICompatProvider(
        model="gemini-2.5-flash",
        base_url="https://generativelanguage.googleapis.com/v1beta/openai",
        api_key=fake_key,
        name="gemini",
        client=client,
    )
    with pytest.raises(AuthError) as exc_info:
        provider.chat(messages=[Message(role="user", content="hi")])
    msg = str(exc_info.value)
    assert fake_key not in msg
    assert "***REDACTED***" in msg
    assert "valid API key" in msg


def test_fetch_url_connect_error_private_address_names_url() -> None:
    """ConnectError carrying private-address detail includes '; Butter cannot fetch <url>'."""
    import httpx

    from butter.tools.fetch_url import FetchUrlTool

    def _handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused: private or local address", request=request)

    tool = FetchUrlTool(
        client=httpx.Client(transport=httpx.MockTransport(_handler)),
        resolver=lambda _host: ["93.184.216.34"],
    )
    res = tool.execute({"url": "https://example.com/"})
    assert not res.ok
    assert "refused: private or local address" in res.output
    assert "; Butter cannot fetch https://example.com/" in res.output
