"""Tests for Block 13G: ddgs backend, fallback circuit breaker, cache, and SearXNG."""

from __future__ import annotations

import importlib
import json
import threading
import types
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from butter.cli import main
from butter.search_backend import (
    DdgsBackend,
    FallbackSearchBackend,
    SearchBackendError,
    SearchResult,
    create_search_backend,
)
from butter.web.cache import SearchCache
from butter.web.searxng import SearxngBackend, SearxngError
from butter.web.setup import managed_searxng_status, stop_managed_searxng


def test_ddgs_backend_mocked_and_missing_extra(monkeypatch: pytest.MonkeyPatch) -> None:
    class _FakeDDGS:
        def __init__(self, timeout=15.0) -> None:
            pass

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def text(self, query: str, max_results: int = 5):
            return [
                {
                    "title": "Python Docs",
                    "href": "https://docs.python.org/3/",
                    "body": "Official Python documentation.",
                }
            ]

    real_import = importlib.import_module

    def _fake_import(name: str, package: str | None = None):
        if name == "ddgs":
            return types.SimpleNamespace(DDGS=_FakeDDGS)
        return real_import(name, package)

    monkeypatch.setattr(importlib, "import_module", _fake_import)
    be = create_search_backend("ddgs")
    assert isinstance(be, DdgsBackend)
    hits = be.search("python docs", max_results=3)
    assert len(hits) == 1
    assert hits[0].url == "https://docs.python.org/3/"

    # Missing extra yields clean message
    def _missing_import(name: str, package: str | None = None):
        raise ImportError(f"missing {name}")

    monkeypatch.setattr(importlib, "import_module", _missing_import)
    with pytest.raises(SearchBackendError, match="butter-agent\\[search\\]"):
        DdgsBackend().search("python")


def test_fallback_circuit_breaker_dedupe_and_block_domains() -> None:
    class _FailingBackend:
        name = "failing"

        def search(self, query: str, max_results: int = 5) -> list[SearchResult]:
            raise SearchBackendError("down")

    class _GoodBackend:
        name = "good"

        def search(self, query: str, max_results: int = 5) -> list[SearchResult]:
            return [
                SearchResult("Spam", "https://spam.example.com/a", "spam"),
                SearchResult("Docs 1", "https://docs.python.org/3", "docs"),
                SearchResult("Docs dup", "https://docs.python.org/3/", "dup"),
            ]

    fb = FallbackSearchBackend(
        [_FailingBackend(), _GoodBackend()],
        circuit_ttl_s=300.0,
        block_domains=["spam.example.com"],
    )
    hits = fb.search("python", max_results=5)
    assert len(hits) == 1
    assert hits[0].url == "https://docs.python.org/3"
    assert fb.is_circuit_open("failing") is True


def test_search_cache_24h_ttl(tmp_path: Path) -> None:
    cache = SearchCache(tmp_path / "search_cache.db", ttl_seconds=86400.0)
    assert cache.get("python", 5) is None
    cache.put("python", 5, [SearchResult("Py", "https://python.org", "Python")])
    got = cache.get("  Python  ", 5)
    assert got is not None
    assert got[0].url == "https://python.org"

    expired = SearchCache(tmp_path / "search_cache.db", ttl_seconds=-1.0)
    assert expired.get("python", 5) is None


def test_searxng_against_local_fake_server() -> None:
    mode = {"status": 200}

    class _Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            if mode["status"] == 403:
                self.send_response(403)
                self.end_headers()
                self.wfile.write(b"Forbidden")
                return
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            payload = {
                "results": [
                    {
                        "title": "PyPI",
                        "url": "https://pypi.org/project/pytest/",
                        "content": "pytest package",
                    }
                ]
            }
            self.wfile.write(json.dumps(payload).encode("utf-8"))

        def log_message(self, format: str, *args) -> None:
            return

    srv = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    port = srv.server_address[1]
    th = threading.Thread(target=srv.serve_forever, daemon=True)
    th.start()
    try:
        be = SearxngBackend(base_url=f"http://127.0.0.1:{port}")
        hits = be.search("pytest", max_results=3)
        assert len(hits) == 1
        assert hits[0].title == "PyPI"

        mode["status"] = 403
        with pytest.raises(SearxngError) as exc_info:
            be.search("pytest", max_results=3)
        assert exc_info.value.error_class == "WEB_JSON_DISABLED"
    finally:
        srv.shutdown()
        srv.server_close()


def test_managed_searxng_state_and_cli_status(tmp_path: Path, capsys) -> None:
    stop_managed_searxng(butter_home=tmp_path)
    st = managed_searxng_status(butter_home=tmp_path)
    assert st["status"] == "stopped"
    rc = main(["--workspace", str(tmp_path), "search", "status"])
    assert rc == 0
    assert "SearXNG:" in capsys.readouterr().out


def test_start_managed_searxng_existing_container_and_daemon(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import shutil
    import subprocess

    from butter.web.setup import start_managed_searxng

    monkeypatch.setattr(shutil, "which", lambda name: "docker")

    # 1. Daemon not running
    monkeypatch.setattr(
        subprocess,
        "run",
        lambda *a, **kw: types.SimpleNamespace(returncode=1, stdout="", stderr="daemon down"),
    )
    ok, msg = start_managed_searxng(butter_home=tmp_path)
    assert ok is False
    assert "daemon is not running" in msg

    # 2. Container already running
    def _run_already_running(cmd, *a, **kw):
        if cmd[1] == "info":
            return types.SimpleNamespace(returncode=0, stdout="27.0\n", stderr="")
        if cmd[1] == "inspect":
            return types.SimpleNamespace(returncode=0, stdout="true\n", stderr="")
        raise AssertionError(f"unexpected docker call: {cmd}")

    monkeypatch.setattr(subprocess, "run", _run_already_running)
    ok2, msg2 = start_managed_searxng(butter_home=tmp_path, port=8888)
    assert ok2 is True
    assert "already running at http://127.0.0.1:8888" in msg2

    # 3. Container stopped -> docker start
    def _run_stopped(cmd, *a, **kw):
        if cmd[1] == "info":
            return types.SimpleNamespace(returncode=0, stdout="27.0\n", stderr="")
        if cmd[1] == "inspect":
            return types.SimpleNamespace(returncode=0, stdout="false\n", stderr="")
        if cmd[1] == "start":
            return types.SimpleNamespace(returncode=0, stdout="butter-searxng\n", stderr="")
        raise AssertionError(f"unexpected docker call: {cmd}")

    monkeypatch.setattr(subprocess, "run", _run_stopped)
    ok3, msg3 = start_managed_searxng(butter_home=tmp_path, port=8888)
    assert ok3 is True
    assert "Started existing SearXNG container" in msg3
