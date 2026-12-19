"""Private-address and SSRF guard for network tools (Session 4.4).

The rule is default-deny: an address is allowed only when `ipaddress` reports it
as globally routable. Two layers use this module:

* The permission engine calls `blocked_url_reason`, which is pure and does no
  DNS, so a literal private address or a refused name is denied before any
  prompt.
* The fetch tool calls `check_host`, which resolves the name and checks every
  returned address. Its default transport also pins each connection to a
  validated address (`GuardedBackend`), so a second DNS answer cannot redirect
  the socket to a private address.

Part 8 will add a separate, scoped loopback client for a local search backend.
This module has no allow-list and no loopback exemption.
"""

from __future__ import annotations

import ipaddress
import socket
from collections.abc import Callable
from typing import Any
from urllib.parse import urlsplit

import httpcore
import httpx

BLOCKED_ADDRESS_MESSAGE = "refused: private or local address"
"""Short refusal message. It never names an alternate form of the address."""

ALLOWED_SCHEMES: tuple[str, ...] = ("http", "https")
REFUSED_NAMES: frozenset[str] = frozenset({"localhost", "metadata.google.internal"})
REFUSED_SUFFIXES: tuple[str, ...] = (".localhost", ".local", ".internal")
EXTRA_BLOCKED_NETWORKS: tuple[ipaddress.IPv4Network, ...] = (
    ipaddress.IPv4Network("192.88.99.0/24"),
)

Resolver = Callable[[str], tuple[str, ...]]
"""A resolver maps a host name to its IP address strings. Tests inject a fake."""


class BlockedAddressError(Exception):
    """Raised when a host is local, private, or otherwise not globally routable."""


class AddressResolutionError(Exception):
    """Raised when a host name cannot be resolved at all."""


def normalize_host(host: str) -> str:
    """Lowercase a host, drop brackets, zone ids, and trailing dots."""
    text = host.strip().lower()
    if text.startswith("[") and text.endswith("]"):
        text = text[1:-1]
    if "%" in text:
        text = text.split("%", 1)[0]
    return text.rstrip(".")


def _parse_ipv4_number_forms(host: str) -> ipaddress.IPv4Address | None:
    """Parse decimal, hex, octal, and shorthand IPv4 forms (1, 0x7f.1, 127.1)."""
    parts = host.split(".")
    if not 1 <= len(parts) <= 4 or any(part == "" for part in parts):
        return None
    values: list[int] = []
    for part in parts:
        try:
            if part.lower().startswith("0x"):
                value = int(part, 16)
            elif len(part) > 1 and part.startswith("0"):
                value = int(part, 8)
            else:
                value = int(part, 10)
        except ValueError:
            return None
        if value < 0:
            return None
        values.append(value)
    if any(value > 255 for value in values[:-1]):
        return None
    tail_bytes = 5 - len(values)
    if values[-1] > 256**tail_bytes - 1:
        return None
    number = 0
    for value in values[:-1]:
        number = (number << 8) | value
    number = (number << (8 * tail_bytes)) | values[-1]
    return ipaddress.IPv4Address(number)


IPAddress = ipaddress.IPv4Address | ipaddress.IPv6Address


def parse_literal_address(host: str) -> IPAddress | None:
    """Return the address a host string spells, or None when it is a name."""
    text = normalize_host(host)
    if not text:
        return None
    try:
        return ipaddress.ip_address(text)
    except ValueError:
        pass
    return _parse_ipv4_number_forms(text)


def _unwrap(addr: IPAddress) -> IPAddress:
    """Return the embedded IPv4 address of a mapped or 6to4 IPv6 address."""
    if isinstance(addr, ipaddress.IPv6Address):
        mapped = addr.ipv4_mapped or addr.sixtofour
        if mapped is not None:
            return mapped
    return addr


def is_allowed_address(addr: IPAddress) -> bool:
    """Return True only for a globally routable address."""
    target = _unwrap(addr)
    if (
        target.is_multicast
        or target.is_reserved
        or target.is_unspecified
        or target.is_loopback
        or target.is_link_local
        or target.is_private
    ):
        return False
    if not target.is_global:
        return False
    if isinstance(target, ipaddress.IPv4Address) and any(
        target in network for network in EXTRA_BLOCKED_NETWORKS
    ):
        return False
    return True


def is_refused_name(host: str) -> bool:
    """Return True for localhost, loopback names, and local metadata names."""
    text = normalize_host(host)
    if not text:
        return True
    if text in REFUSED_NAMES:
        return True
    return any(text.endswith(suffix) for suffix in REFUSED_SUFFIXES)


def literal_refusal(host: str) -> str | None:
    """Return a refusal reason for a literal address or refused name, else None."""
    if is_refused_name(host):
        return BLOCKED_ADDRESS_MESSAGE
    addr = parse_literal_address(host)
    if addr is not None and not is_allowed_address(addr):
        return BLOCKED_ADDRESS_MESSAGE
    return None


def blocked_url_reason(url: str) -> str | None:
    """Pure, DNS-free refusal reason for a network tool URL, or None.

    Used by the permission engine so obvious private targets never reach a
    prompt.
    """
    parsed = urlsplit(url.strip())
    scheme = parsed.scheme.lower()
    if not scheme:
        return None
    if scheme not in ALLOWED_SCHEMES:
        shown = scheme or "(none)"
        return f"scheme '{shown}' is not allowed; only http and https can be fetched"
    if not parsed.hostname:
        return "the URL has no host name"
    return literal_refusal(parsed.hostname)


def resolve_host(host: str) -> tuple[str, ...]:
    """Resolve a host name to its address strings with the system resolver."""
    infos = socket.getaddrinfo(host, None, proto=socket.IPPROTO_TCP)
    addresses: list[str] = []
    for info in infos:
        address = str(info[4][0])
        if address not in addresses:
            addresses.append(address)
    return tuple(addresses)


def check_host(host: str, resolver: Resolver | None = None) -> tuple[str, ...]:
    """Validate one host name and every address it resolves to.

    Raises `BlockedAddressError` for local or private targets and
    `AddressResolutionError` when the name cannot be resolved. A name that
    returns no address is refused.
    """
    text = normalize_host(host)
    reason = literal_refusal(text)
    if reason is not None:
        raise BlockedAddressError(reason)
    literal = parse_literal_address(text)
    if literal is not None:
        return (_unwrap(literal).compressed,)

    resolve = resolver or resolve_host
    try:
        addresses = tuple(resolve(text))
    except OSError as exc:
        raise AddressResolutionError(f"could not resolve host '{text}'") from exc
    if not addresses:
        raise AddressResolutionError(f"could not resolve host '{text}'")
    for address in addresses:
        parsed = parse_literal_address(address)
        if parsed is None or not is_allowed_address(parsed):
            raise BlockedAddressError(BLOCKED_ADDRESS_MESSAGE)
    return addresses


class GuardedBackend(httpcore.SyncBackend):
    """Connect to a validated IP while keeping the host name for TLS.

    httpcore calls `connect_tcp` with the request host; TLS then uses that same
    host name for SNI and certificate checks. This backend resolves once,
    validates every address, and opens the socket to a validated IP, so a
    rebinding DNS answer cannot move the connection to a private address.
    """

    def __init__(self, resolver: Resolver | None = None) -> None:
        super().__init__()
        self._resolver = resolver

    def connect_tcp(
        self,
        host: str,
        port: int,
        timeout: float | None = None,
        local_address: str | None = None,
        socket_options: Any = None,
    ) -> httpcore.NetworkStream:
        """Validate the host, then connect to the first address that works."""
        addresses = check_host(host, self._resolver)
        for address in addresses[:-1]:
            try:
                return self._connect_validated(
                    address, port, timeout, local_address, socket_options
                )
            except OSError:
                continue
        return self._connect_validated(
            addresses[-1], port, timeout, local_address, socket_options
        )

    def _connect_validated(
        self,
        address: str,
        port: int,
        timeout: float | None,
        local_address: str | None,
        socket_options: Any,
    ) -> httpcore.NetworkStream:
        """Open the socket to an already validated address."""
        return super().connect_tcp(
            address,
            port,
            timeout=timeout,
            local_address=local_address,
            socket_options=socket_options,
        )


def build_guarded_transport(resolver: Resolver | None = None) -> httpx.HTTPTransport:
    """Build an HTTP transport that pins every connection to a validated IP.

    Proxy environment variables are ignored (`trust_env=False`), because a proxy
    would hide the real destination from the guard.
    """
    transport = httpx.HTTPTransport(trust_env=False)
    transport._pool = httpcore.ConnectionPool(
        ssl_context=httpx.create_ssl_context(trust_env=False),
        network_backend=GuardedBackend(resolver),
    )
    return transport
