"""URL rules and address checks that keep fetching away from local networks."""

from __future__ import annotations

import asyncio
import ipaddress
import socket
from collections.abc import Awaitable, Callable, Sequence
from urllib.parse import SplitResult, urlsplit, urlunsplit

Resolver = Callable[[str, int], Awaitable[Sequence[str]]]
_ALLOWED_PORTS = (80, 443)


class UnsafeUrl(ValueError):
    """The URL cannot be fetched safely."""


def _is_public(ip: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    return not (
        ip.is_multicast
        or ip.is_unspecified
        or ip.is_loopback
        or ip.is_link_local
        or not ip.is_global
    )


def is_public_address(address: str) -> bool:
    """True only for an address that is safe to reach on the public internet."""
    raw = address.split("%", 1)[0]
    try:
        ip = ipaddress.ip_address(raw)
    except ValueError:
        return False
    if isinstance(ip, ipaddress.IPv6Address):
        if ip.ipv4_mapped is not None:
            return _is_public(ip.ipv4_mapped)
        if ip.sixtofour is not None or ip.teredo is not None:
            return False
    return _is_public(ip)


def ascii_hostname(hostname: str) -> str:
    """Return a lower-case ASCII hostname, using IDNA where needed."""
    lowered = hostname.lower()
    if all(ord(char) < 128 for char in lowered):
        return lowered
    try:
        return lowered.encode("idna").decode("ascii")
    except UnicodeError as error:
        raise UnsafeUrl("URL host is not a valid name") from error


def clean_url(url: str) -> str:
    """Validate a URL and remove its fragment. Raise UnsafeUrl when it is not allowed."""
    if not isinstance(url, str):
        raise UnsafeUrl("URL must be text")
    candidate = url.strip(" ")
    if not candidate:
        raise UnsafeUrl("URL must not be empty")
    if any(ord(char) < 0x20 or ord(char) == 0x7F for char in candidate):
        raise UnsafeUrl("URL contains control characters")
    if any(char.isspace() for char in candidate):
        raise UnsafeUrl("URL contains whitespace")
    if "\\" in candidate:
        raise UnsafeUrl("URL must not contain a backslash")
    try:
        parts = urlsplit(candidate)
        scheme = parts.scheme.lower()
        hostname = parts.hostname
        port = parts.port
    except ValueError as error:
        raise UnsafeUrl("URL is not valid") from error
    if scheme not in ("http", "https"):
        raise UnsafeUrl("URL must use http or https")
    if not parts.netloc or not hostname:
        raise UnsafeUrl("URL must have a host")
    if "@" in parts.netloc:
        raise UnsafeUrl("URL must not contain a username")
    if "%" in hostname:
        raise UnsafeUrl("URL host must not contain an escape or zone")
    host = ascii_hostname(hostname)
    effective = port if port is not None else (443 if scheme == "https" else 80)
    if effective not in _ALLOWED_PORTS:
        raise UnsafeUrl("URL port must be 80 or 443")
    host_for_url = f"[{host}]" if ":" in host else host
    netloc = host_for_url + (f":{parts.port}" if parts.port is not None else "")
    return urlunsplit((scheme, netloc, parts.path or "/", parts.query, ""))


def effective_port(url: str) -> int:
    parts = urlsplit(url)
    return (
        parts.port if parts.port is not None else (443 if parts.scheme.lower() == "https" else 80)
    )


def origin_key(url: str) -> str:
    parts = urlsplit(clean_url(url))
    host = parts.hostname or ""
    return f"{parts.scheme.lower()}://{host}:{effective_port(url)}"


def host_header(cleaned_url: str) -> str:
    parts = urlsplit(cleaned_url)
    host = parts.hostname or ""
    if ":" in host:
        host = f"[{host}]"
    if parts.port is not None:
        host = f"{host}:{parts.port}"
    return host


def connect_url(cleaned_url: str, address: str) -> str:
    """Build the request URL that connects to the already checked IP address."""
    parts = urlsplit(cleaned_url)
    host = f"[{address}]" if ":" in address else address
    netloc = host + (f":{parts.port}" if parts.port is not None else "")
    return urlunsplit((parts.scheme, netloc, parts.path or "/", parts.query, ""))


async def system_resolver(hostname: str, port: int) -> Sequence[str]:
    infos = await asyncio.get_running_loop().getaddrinfo(hostname, port, type=socket.SOCK_STREAM)
    return [str(info[4][0]) for info in infos]


async def resolve_public(
    url: str, *, resolver: Resolver = system_resolver
) -> tuple[str, tuple[str, ...]]:
    """Validate a URL, resolve its host, and require every address to be public."""
    cleaned = clean_url(url)
    parts: SplitResult = urlsplit(cleaned)
    hostname = parts.hostname or ""
    try:
        raw_addresses = await resolver(hostname, effective_port(cleaned))
    except UnsafeUrl:
        raise
    except (OSError, UnicodeError) as error:
        raise UnsafeUrl(f"could not resolve host {hostname!r}") from error

    addresses: list[str] = []
    for item in raw_addresses:
        address = str(item).split("%", 1)[0]
        if address not in addresses:
            addresses.append(address)
    if not addresses:
        raise UnsafeUrl("host did not resolve to an address")
    if not all(is_public_address(address) for address in addresses):
        raise UnsafeUrl("URL resolves to a non-public network address")
    return cleaned, tuple(addresses)
