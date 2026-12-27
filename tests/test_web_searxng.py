"""Tests for Phase 8 Sessions 8.20 & 8.21: SearXNG backend, setup, doctor."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest

from butter.cli import main
from butter.health.doctor import check_web_and_mcp_health
from butter.web.searxng import (
    MAX_RESPONSE_BYTES,
    SearxngBackend,
    SearxngError,
    validate_search_query,
    validate_searxng_url,
)
from butter.web.setup import (
    load_web_capability,
    searxng_setup_instructions,
    web_capabilities_path,
    write_searxng_config,
)
from butter.web.setup import (
    test_searxng_instance as probe_searxng_instance,
)


def _mock_transport(status: int, body: bytes | dict, *, headers: dict | None = None):
    def _handler(request: httpx.Request) -> httpx.Response:
        del request
        if isinstance(body, dict):
            return httpx.Response(status, json=body, headers=headers)
        return httpx.Response(status, content=body, headers=headers)

    return httpx.MockTransport(_handler)


def test_searxng_returns_5_normalized_capped_results() -> None:
    payload = {
        "results": [
            {
                "title": f"Result {i}",
                "url": f"https://example.com/p{i}",
                "content": f"<p>{'word ' * 80}</p>",
                "engine": "duckduckgo",
            }
            for i in range(7)
        ]
        + [
            {"title": "Dup", "url": "https://example.com/p0/", "content": "dup", "engine": "brave"},
            {"title": "Bad", "url": "ftp://example.com/x", "content": "ftp", "engine": "brave"},
            {
                "title": "Blocked",
                "url": "https://spam.example/x",
                "content": "ad",
                "engine": "brave",
            },
        ]
    }
    backend = SearxngBackend(
        "http://127.0.0.1:8888",
        blocked_domains=("spam.example",),
        transport=_mock_transport(200, payload),
    )
    hits = backend.search("python asyncio", max_results=5)
    assert len(hits) == 5
    assert all("<p>" not in h.snippet for h in hits)
    assert all(len(h.snippet) <= 240 for h in hits)
    assert all("spam.example" not in h.url for h in hits)


@pytest.mark.parametrize(
    ("status", "expected_class"),
    [
        (403, "WEB_JSON_DISABLED"),
        (429, "WEB_RATE_LIMITED"),
        (302, "WEB_BACKEND_DOWN"),
    ],
)
def test_searxng_error_mapping(status: int, expected_class: str) -> None:
    backend = SearxngBackend(
        "http://127.0.0.1:8888",
        transport=_mock_transport(status, b"{}", headers={"Location": "http://evil.example"}),
        sleep_fn=lambda _s: None,
    )
    with pytest.raises(SearxngError) as exc_info:
        backend.search("test")
    assert exc_info.value.error_class == expected_class


def test_searxng_empty_connect_error_and_1mb_cap() -> None:
    empty_backend = SearxngBackend(
        "http://127.0.0.1:8888", transport=_mock_transport(200, {"results": []})
    )
    with pytest.raises(SearxngError) as e_empty:
        empty_backend.search("test")
    assert e_empty.value.error_class == "WEB_EMPTY"

    def _connect_fail(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("connection refused", request=request)

    down_backend = SearxngBackend(
        "http://127.0.0.1:8888", transport=httpx.MockTransport(_connect_fail)
    )
    with pytest.raises(SearxngError) as e_down:
        down_backend.search("test")
    assert e_down.value.error_class == "WEB_BACKEND_DOWN"

    huge = b'{"results": []}' + b" " * (MAX_RESPONSE_BYTES + 10)
    big_backend = SearxngBackend(
        "http://127.0.0.1:8888", transport=_mock_transport(200, huge)
    )
    with pytest.raises(SearxngError) as e_big:
        big_backend.search("test")
    assert e_big.value.error_class == "WEB_TOO_BIG"


def test_query_hygiene_and_url_validation() -> None:
    assert validate_search_query("  fastapi release  ") == "fastapi release"
    with pytest.raises(SearxngError):
        validate_search_query("line1\nline2")
    with pytest.raises(SearxngError):
        validate_search_query("x" * 201)
    with pytest.raises(SearxngError):
        validate_search_query("read .env file")
    with pytest.raises(SearxngError):
        validate_search_query("my-secret-canary", extra_secrets=("my-secret-canary",))

    clean, warn = validate_searxng_url("http://127.0.0.1:8888")
    assert clean == "http://127.0.0.1:8888" and warn is None
    with pytest.raises(SearxngError):
        validate_searxng_url("http://192.168.1.50:8888", allow_private=False)
    _, priv_warn = validate_searxng_url("http://192.168.1.50:8888", allow_private=True)
    assert priv_warn is not None


def test_setup_write_config_test_and_doctor(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("BUTTER_HOME", str(tmp_path / "home"))
    assert "127.0.0.1:8888" in searxng_setup_instructions()
    cfg_dir = tmp_path / "sx"
    rc = main(["search", "setup", "--write-config", str(cfg_dir)])
    assert rc == 0
    settings = cfg_dir / "settings.yml"
    assert settings.is_file()
    settings_text = settings.read_text(encoding="utf-8")
    assert "    - json" in settings_text
    assert '  secret_key: "' in settings_text
    assert "ultrasecretkey" not in settings_text

    cap_file = tmp_path / "web-capabilities.toml"
    ok, msg, info = probe_searxng_instance(
        "http://127.0.0.1:8888",
        transport=_mock_transport(
            200,
            {
                "results": [
                    {
                        "title": "Py",
                        "url": "https://python.org",
                        "content": "ok",
                        "engine": "ddg",
                    }
                ]
            },
        ),
        capabilities_file=cap_file,
    )
    assert ok is True and info["json_enabled"] is True
    assert "Test ok" in msg
    assert load_web_capability(cap_file)["searxng"]["json_enabled"] is True

    # Doctor checks: non-loopback + port overlap + default secret + unpinned npx
    bad_settings = tmp_path / "bad_settings.yml"
    bad_settings.write_text('server:\n  secret_key: "ultrasecretkey"\n', encoding="utf-8")
    checks = check_web_and_mcp_health(
        searxng_url="http://0.0.0.0:8080",
        searxng_allow_private=True,
        searxng_settings_path=bad_settings,
        llama_ports=(8080,),
        mcp_servers=(SimpleNamespace(name="sx", command="npx", args=("@pkg/srv@latest",)),),
    )
    labels = {c.label for c in checks}
    assert {"SearXNG binding", "SearXNG port", "SearXNG secret_key", "MCP pinning (sx)"} <= labels
    _ = write_searxng_config
    _ = capsys.readouterr()
    assert json.dumps(info)

    # Extra coverage for web/ edge branches
    assert web_capabilities_path().name == "web-capabilities.toml"
    assert load_web_capability(tmp_path / "missing.toml") is None
    corrupt = tmp_path / "corrupt.toml"
    corrupt.write_text("bad = [", encoding="utf-8")
    assert load_web_capability(corrupt) is None
    ok_fail, msg_fail, info_fail = probe_searxng_instance(
        "http://127.0.0.1:8888",
        transport=_mock_transport(403, b"forbidden"),
        capabilities_file=cap_file,
    )
    assert ok_fail is False and info_fail["json_enabled"] is False
    assert "WEB_JSON_DISABLED" in msg_fail
    with pytest.raises(SearxngError):
        validate_search_query("   ")
    with pytest.raises(SearxngError):
        validate_searxng_url("ftp://127.0.0.1:8888")
    with pytest.raises(SearxngError):
        validate_searxng_url("http:///search")
    with pytest.raises(SearxngError):
        validate_searxng_url("http://example.com:8888", allow_private=False)
    _, http_warn = validate_searxng_url("http://example.com:8888", allow_private=True)
    assert http_warn is not None
    clean_https, warn_https = validate_searxng_url("https://search.example.com")
    assert clean_https == "https://search.example.com" and warn_https is None
    assert validate_searxng_url("http://[::1]:8888")[0] == "http://[::1]:8888"

    def _timeout(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("timed out", request=request)

    with pytest.raises(SearxngError) as e_to:
        SearxngBackend(
            "http://127.0.0.1:8888", transport=httpx.MockTransport(_timeout)
        ).search("test")
    assert e_to.value.error_class == "WEB_BACKEND_DOWN"

    with pytest.raises(SearxngError):
        SearxngBackend(
            "http://127.0.0.1:8888", transport=_mock_transport(200, b"[]")
        ).search("test")

    hits_mixed = SearxngBackend(
        "http://127.0.0.1:8888",
        transport=_mock_transport(
            200,
            {
                "results": [
                    "bad-item",
                    {"title": "Ok", "url": "https://ok.example", "content": "hi"},
                ]
            },
        ),
    ).search("test")
    assert len(hits_mixed) == 1
