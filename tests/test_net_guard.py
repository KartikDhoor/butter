"""Tests for Session 4.4: private-address and SSRF blocking in fetch_url.

Every test uses a fake resolver. No test performs real DNS or network I/O.
"""

from __future__ import annotations

import socket
from typing import Any
from urllib.parse import urlsplit

import httpcore
import httpx
import pytest

from butter.core import ToolCall
from butter.permissions.engine import PermissionEngine
from butter.tools import FetchUrlTool
from butter.tools.net_guard import (
    BLOCKED_ADDRESS_MESSAGE,
    AddressResolutionError,
    BlockedAddressError,
    GuardedBackend,
    blocked_url_reason,
    build_guarded_transport,
    check_host,
    is_allowed_address,
    is_refused_name,
    normalize_host,
    parse_literal_address,
    resolve_host,
)

PUBLIC_IPV4 = "93.184.216.34"
PUBLIC_IPV6 = "2606:4700:10::6816:1568"
PUBLIC_HOSTS: dict[str, tuple[str, ...]] = {
    "example.com": (PUBLIC_IPV4,),
    "docs.python.org": ("151.101.64.223",),
    "ipv6.example.com": (PUBLIC_IPV6,),
}


def fake_resolver(host: str) -> tuple[str, ...]:
    """Resolve public test hosts only; everything else does not resolve."""
    return PUBLIC_HOSTS.get(host, ())


def make_tool(
    resolver: Any = None,
    handler: Any = None,
) -> tuple[FetchUrlTool, list[str]]:
    """Build a tool over a MockTransport and record every request URL."""
    requested: list[str] = []

    def _handler(request: httpx.Request) -> httpx.Response:
        requested.append(str(request.url))
        if handler is not None:
            return handler(request)
        return httpx.Response(
            200,
            headers={"Content-Type": "text/plain; charset=utf-8"},
            content=b"public page",
        )

    client = httpx.Client(transport=httpx.MockTransport(_handler))
    return FetchUrlTool(client=client, resolver=resolver or fake_resolver), requested


REFUSED_URLS: tuple[str, ...] = (
    # Loopback names, with case, port, and trailing dot variants
    "http://localhost/",
    "http://LOCALHOST:11434/",
    "http://localhost./",
    "http://LocalHost:8000/api",
    "http://sub.localhost/",
    # Local and internal suffixes, including metadata
    "http://app.local/",
    "http://svc.internal/",
    "http://metadata.google.internal/computeMetadata/v1/",
    "http://Metadata.Google.Internal./",
    # Canonical loopback and private IPv4
    "http://127.0.0.1/",
    "http://127.0.0.1:8000/health",
    "http://127.0.1.1/",
    "http://10.0.0.5/",
    "http://10.255.255.254/",
    "http://172.16.0.1/",
    "http://192.168.1.1/",
    "http://192.168.255.255/",
    # Link-local, cloud metadata, CGNAT
    "http://169.254.169.254/latest/meta-data/",
    "http://169.254.1.1/",
    "http://100.64.0.1/",
    "http://100.127.255.254/",
    # Zero and reserved ranges
    "http://0.0.0.0/",
    "http://0/",
    "http://240.0.0.1/",
    "http://255.255.255.255/",
    "http://192.88.99.1/",
    "http://198.18.0.1/",
    "http://192.0.2.10/",
    "http://198.51.100.7/",
    "http://203.0.113.9/",
    # Decimal, hex, octal, and shorthand IPv4 forms
    "http://2130706433/",
    "http://0x7f000001/",
    "http://0x7f.1/",
    "http://0x7f.0.0.1/",
    "http://017700000001/",
    "http://0177.0.0.1/",
    "http://127.1/",
    # IPv6 loopback, link-local, unique-local, and zone ids
    "http://[::]/",
    "http://[::1]/",
    "http://[::1]:8080/",
    "http://[fe80::1]/",
    "http://[fe80::1%eth0]/",
    "http://[fc00::1]/",
    "http://[fd12:3456:789a::1]/",
    "http://[2001:db8::1]/",
    "http://[2001:db8::1%25eth0]/",
    # IPv4-mapped IPv6
    "http://[::ffff:127.0.0.1]/",
    "http://[::ffff:10.0.0.1]/",
    "http://[::ffff:7f00:1]/",
    # Multicast
    "http://224.0.0.1/",
    "http://239.255.255.250/",
)


@pytest.mark.parametrize("url", REFUSED_URLS)
def test_private_and_local_urls_are_refused_with_zero_requests(url: str) -> None:
    tool, requested = make_tool()
    result = tool.execute({"url": url})
    assert result.ok is False
    assert BLOCKED_ADDRESS_MESSAGE in result.output
    assert requested == []


@pytest.mark.parametrize("url", REFUSED_URLS)
def test_private_and_local_urls_are_refused_by_check_host(url: str) -> None:
    host = urlsplit(url).hostname or ""
    with pytest.raises(BlockedAddressError):
        check_host(host, fake_resolver)


@pytest.mark.parametrize(
    "url",
    [
        "https://example.com/",
        "http://example.com/page",
        "https://docs.python.org/3/library/pathlib.html",
        "https://ipv6.example.com/",
        "http://93.184.216.34/",
        "http://[2606:4700:10::6816:1568]/",
    ],
)
def test_public_targets_still_pass(url: str) -> None:
    tool, requested = make_tool()
    result = tool.execute({"url": url})
    assert result.ok is True, result.output
    assert "public page" in result.output
    assert len(requested) == 1


def test_name_resolving_to_private_address_is_refused() -> None:
    tool, requested = make_tool(resolver=lambda host: ("10.1.2.3",))
    result = tool.execute({"url": "http://intranet.test/"})
    assert result.ok is False
    assert BLOCKED_ADDRESS_MESSAGE in result.output
    assert requested == []


def test_name_resolving_to_public_and_private_addresses_is_refused() -> None:
    tool, requested = make_tool(resolver=lambda host: (PUBLIC_IPV4, "127.0.0.1"))
    result = tool.execute({"url": "http://mixed.test/"})
    assert result.ok is False
    assert BLOCKED_ADDRESS_MESSAGE in result.output
    assert requested == []


def test_unresolvable_name_is_refused_with_dns_message() -> None:
    tool, requested = make_tool()
    result = tool.execute({"url": "http://does-not-resolve.test/"})
    assert result.ok is False
    assert "DNS failure: could not resolve host 'does-not-resolve.test'" in result.output
    assert requested == []


def test_resolver_oserror_is_refused_with_dns_message() -> None:
    def failing(host: str) -> tuple[str, ...]:
        raise OSError("name or service not known")

    tool, requested = make_tool(resolver=failing)
    result = tool.execute({"url": "http://broken.test/"})
    assert result.ok is False
    assert "DNS failure" in result.output
    assert requested == []


def test_same_host_redirect_rechecks_resolution() -> None:
    answers = {"n": 0}

    def rebinding(host: str) -> tuple[str, ...]:
        answers["n"] += 1
        return (PUBLIC_IPV4,) if answers["n"] <= 2 else ("127.0.0.1",)

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(302, headers={"Location": "/next"})

    tool, requested = make_tool(resolver=rebinding, handler=handler)
    result = tool.execute({"url": "https://example.com/start"})
    assert result.ok is False
    assert BLOCKED_ADDRESS_MESSAGE in result.output
    assert len(requested) == 1


def test_cross_host_redirect_to_private_address_is_refused() -> None:
    addresses = {"example.com": (PUBLIC_IPV4,), "intranet.test": ("192.168.0.5",)}

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(302, headers={"Location": "https://intranet.test/secret"})

    tool, requested = make_tool(resolver=lambda host: addresses[host], handler=handler)
    result = tool.execute({"url": "https://example.com/start"})
    assert result.ok is False
    assert "different host" in result.output
    assert "refused" in result.output
    assert requested == ["https://example.com/start"]


def test_cross_host_redirect_to_public_host_reports_target_without_request() -> None:
    addresses = {"example.com": (PUBLIC_IPV4,), "other.example.org": ("1.1.1.1",)}

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(302, headers={"Location": "https://other.example.org/page"})

    tool, requested = make_tool(resolver=lambda host: addresses[host], handler=handler)
    result = tool.execute({"url": "https://example.com/start"})
    assert result.ok is False
    assert "https://other.example.org/page" in result.output
    assert len(requested) == 1
    assert "other.example.org" not in requested[0]


@pytest.mark.parametrize(
    "host,expected",
    [
        ("2130706433", "127.0.0.1"),
        ("0x7f000001", "127.0.0.1"),
        ("0x7f.1", "127.0.0.1"),
        ("017700000001", "127.0.0.1"),
        ("127.1", "127.0.0.1"),
        ("8.8.8.8", "8.8.8.8"),
        ("example.com", None),
        ("1.2.3.4.5", None),
    ],
)
def test_parse_literal_address(host: str, expected: str | None) -> None:
    parsed = parse_literal_address(host)
    assert (str(parsed) if parsed is not None else None) == expected


@pytest.mark.parametrize(
    "address,allowed",
    [
        ("93.184.216.34", True),
        ("1.1.1.1", True),
        ("2606:4700:10::6816:1568", True),
        ("224.0.0.1", False),
        ("100.64.0.1", False),
        ("192.88.99.1", False),
        ("203.0.113.9", False),
        ("::ffff:127.0.0.1", False),
    ],
)
def test_is_allowed_address(address: str, allowed: bool) -> None:
    parsed = parse_literal_address(address)
    assert parsed is not None
    assert is_allowed_address(parsed) is allowed


@pytest.mark.parametrize(
    "url",
    [
        "ftp://example.com/file",
        "file:///C:/secret.txt",
        "https:///nohost",
        "http://localhost/",
        "http://127.0.0.1/",
        "http://[::1]/",
    ],
)
def test_blocked_url_reason_is_pure_and_refuses(url: str) -> None:
    assert blocked_url_reason(url) is not None


@pytest.mark.parametrize(
    "url",
    ["https://example.com/", "http://1.1.1.1/", "http://[2606:4700::1111]/"],
)
def test_blocked_url_reason_allows_public_targets(url: str) -> None:
    assert blocked_url_reason(url) is None


def test_normalize_host_strips_brackets_and_zone_ids() -> None:
    assert normalize_host("[::1]") == "::1"
    assert normalize_host("FE80::1%eth0") == "fe80::1"
    assert normalize_host("Example.COM.") == "example.com"


@pytest.mark.parametrize(
    "host",
    ["a.b", "-1", "256.1.1.1", "1.16777216", "1.2.3.4.5", ""],
)
def test_parse_literal_address_rejects_invalid_number_forms(host: str) -> None:
    assert parse_literal_address(host) is None


def test_empty_name_is_refused() -> None:
    assert is_refused_name("") is True


def test_blocked_url_reason_ignores_urls_without_a_scheme() -> None:
    assert blocked_url_reason("not-a-url") is None


def test_resolve_host_deduplicates_getaddrinfo_answers(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    infos = [
        (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 0)),
        (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 0)),
        (socket.AF_INET6, socket.SOCK_STREAM, 6, "", ("2606:4700::1111", 0, 0, 0)),
    ]
    monkeypatch.setattr(socket, "getaddrinfo", lambda *a, **k: infos)
    assert resolve_host("example.com") == ("93.184.216.34", "2606:4700::1111")


def test_guarded_backend_opens_a_socket_to_the_validated_address() -> None:
    listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    listener.bind(("127.0.0.1", 0))
    listener.listen(1)
    listener.settimeout(10.0)
    port = int(listener.getsockname()[1])
    backend = GuardedBackend()
    stream = backend._connect_validated("127.0.0.1", port, 5.0, None, None)
    try:
        client, _ = listener.accept()
        client.close()
    finally:
        stream.close()
        listener.close()


def test_check_host_raises_for_empty_resolution() -> None:
    with pytest.raises(AddressResolutionError):
        check_host("empty.test", lambda host: ())


class _RecordingBackend(GuardedBackend):
    """Record the address that the guarded backend hands to the connector."""

    def __init__(self, resolver: Any = None) -> None:
        super().__init__(resolver)
        self.connected: list[str] = []

    def _connect_validated(
        self,
        address: str,
        port: int,
        timeout: float | None,
        local_address: str | None,
        socket_options: Any,
    ) -> httpcore.NetworkStream:
        self.connected.append(address)
        return httpcore.MockStream(bytearray())


def test_guarded_backend_connects_to_the_validated_ip() -> None:
    backend = _RecordingBackend(fake_resolver)
    backend.connect_tcp("example.com", 443)
    assert backend.connected == [PUBLIC_IPV4]


def test_guarded_backend_refuses_private_resolution_before_connecting() -> None:
    backend = _RecordingBackend(lambda host: ("10.0.0.7",))
    with pytest.raises(BlockedAddressError):
        backend.connect_tcp("intranet.test", 80)
    assert backend.connected == []


class _FlakyBackend(GuardedBackend):
    """Fail the first N connects, then succeed, and record every attempt."""

    def __init__(self, resolver: Any, fail_count: int) -> None:
        super().__init__(resolver)
        self.attempts: list[str] = []
        self.fail_count = fail_count

    def _connect_validated(
        self,
        address: str,
        port: int,
        timeout: float | None,
        local_address: str | None,
        socket_options: Any,
    ) -> httpcore.NetworkStream:
        self.attempts.append(address)
        if len(self.attempts) <= self.fail_count:
            raise OSError("no route to host")
        return httpcore.MockStream(bytearray())


def test_guarded_backend_tries_each_validated_address_in_order() -> None:
    dual_stack = lambda host: (PUBLIC_IPV6, PUBLIC_IPV4)  # noqa: E731
    backend = _FlakyBackend(dual_stack, fail_count=1)
    backend.connect_tcp("dual.example.com", 443)
    assert backend.attempts == [PUBLIC_IPV6, PUBLIC_IPV4]


def test_guarded_backend_raises_when_every_address_fails() -> None:
    dual_stack = lambda host: (PUBLIC_IPV6, PUBLIC_IPV4)  # noqa: E731
    backend = _FlakyBackend(dual_stack, fail_count=2)
    with pytest.raises(OSError, match="no route to host"):
        backend.connect_tcp("dual.example.com", 443)
    assert backend.attempts == [PUBLIC_IPV6, PUBLIC_IPV4]


def test_guarded_backend_refuses_mixed_answer_before_any_connect() -> None:
    backend = _FlakyBackend(lambda host: (PUBLIC_IPV6, "fd00::1"), fail_count=0)
    with pytest.raises(BlockedAddressError):
        backend.connect_tcp("dual.example.com", 443)
    assert backend.attempts == []


def test_trusted_mode_and_domain_grant_cannot_bypass_private_hard_deny() -> None:
    engine = PermissionEngine(mode="trusted")
    tool, _ = make_tool()
    engine.domain_grants.add("example.com:80")
    for url in (
        "http://127.0.0.1/admin",
        "http://example.com@127.0.0.1/",
        "http://localhost:11434/",
        "http://169.254.169.254/latest/meta-data/",
        "http://[::1]:8080/",
    ):
        decision = engine.decide(tool, {"url": url})
        assert getattr(decision, "allowed", None) is False
        assert "Blocked address" in getattr(decision, "reason", "")


def test_domain_grant_cannot_bypass_private_dns_answer(tmp_path: Any) -> None:
    from butter.permissions.engine import NeedsAsk
    from butter.permissions.guard import WorkspaceGuard
    from butter.tools import ToolExecutor, ToolRegistry

    tool, requested = make_tool(resolver=lambda host: ("192.168.0.9",))
    registry = ToolRegistry()
    registry.register(tool)
    engine = PermissionEngine(mode="trusted")
    engine.domain_grants.add("intranet.test:443")
    prompts: list[NeedsAsk] = []

    def prompt(ask: NeedsAsk) -> str:
        prompts.append(ask)
        return "y"

    executor = ToolExecutor(
        registry=registry,
        guard=WorkspaceGuard(root=tmp_path),
        policy=engine,
        prompt_fn=prompt,
    )
    result = executor.run(
        ToolCall(id="g1", name="fetch_url", arguments={"url": "https://intranet.test/"})
    )
    assert result.ok is False
    assert BLOCKED_ADDRESS_MESSAGE in result.output
    assert prompts == []
    assert requested == []


def test_transport_ignores_proxy_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in (
        "HTTP_PROXY",
        "HTTPS_PROXY",
        "ALL_PROXY",
        "http_proxy",
        "https_proxy",
        "all_proxy",
    ):
        monkeypatch.setenv(name, "http://127.0.0.1:9")
    monkeypatch.delenv("NO_PROXY", raising=False)
    monkeypatch.delenv("no_proxy", raising=False)

    transport = build_guarded_transport(fake_resolver)
    assert type(transport._pool) is httpcore.ConnectionPool
    assert isinstance(transport._pool._network_backend, GuardedBackend)


def test_engine_denies_literal_private_targets_without_dns(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import butter.tools.net_guard as net_guard

    def _no_dns(host: str) -> tuple[str, ...]:
        raise AssertionError("PermissionEngine must not resolve names")

    monkeypatch.setattr(net_guard, "resolve_host", _no_dns)
    engine = PermissionEngine(mode="ask")
    tool, _ = make_tool()
    for url in (
        "http://127.0.0.1/",
        "http://localhost:11434/",
        "http://169.254.169.254/",
        "ftp://example.com/file",
    ):
        decision = engine.decide(tool, {"url": url})
        assert not isinstance(decision, type(None))
        assert getattr(decision, "allowed", None) is False
        assert "Blocked address" in getattr(decision, "reason", "")


def test_engine_still_prompts_for_public_targets() -> None:
    from butter.permissions.engine import NeedsAsk

    engine = PermissionEngine(mode="ask")
    tool, _ = make_tool()
    decision = engine.decide(tool, {"url": "https://example.com/page"})
    assert isinstance(decision, NeedsAsk)


def test_executor_blocks_private_target_without_prompt(tmp_path: Any) -> None:
    from butter.permissions.guard import WorkspaceGuard
    from butter.tools import ToolExecutor, ToolRegistry

    tool, requested = make_tool()
    registry = ToolRegistry()
    registry.register(tool)
    prompts: list[Any] = []

    def prompt(ask: Any) -> str:
        prompts.append(ask)
        return "y"

    executor = ToolExecutor(
        registry=registry,
        guard=WorkspaceGuard(root=tmp_path),
        policy=PermissionEngine(mode="ask"),
        prompt_fn=prompt,
    )
    result = executor.run(
        ToolCall(id="n1", name="fetch_url", arguments={"url": "http://localhost:11434/"})
    )
    assert result.ok is False
    assert "Blocked address" in result.output
    assert prompts == []
    assert requested == []
