from __future__ import annotations

import asyncio
import ipaddress
import socket
from urllib.parse import SplitResult, urlsplit, urlunsplit


class UnsafeUrlError(ValueError):
    pass


def normalize_url(raw_url: str) -> str:
    value = raw_url.strip()
    if not value:
        raise UnsafeUrlError("URL is required")
    if "://" not in value:
        value = f"https://{value}"

    parsed = urlsplit(value)
    scheme = parsed.scheme.lower()
    if scheme not in {"http", "https"}:
        raise UnsafeUrlError("Only HTTP and HTTPS URLs are allowed")
    if parsed.username or parsed.password:
        raise UnsafeUrlError("URLs containing credentials are not allowed")
    if not parsed.hostname:
        raise UnsafeUrlError("URL must contain a hostname")
    if parsed.port and parsed.port not in {80, 443}:
        raise UnsafeUrlError("Only ports 80 and 443 are allowed")

    host = parsed.hostname.rstrip(".").lower()
    if host == "localhost" or host.endswith(".localhost"):
        raise UnsafeUrlError("Localhost is not allowed")
    try:
        literal = ipaddress.ip_address(host)
    except ValueError:
        literal = None
    if literal is not None and not is_public_ip(str(literal)):
        raise UnsafeUrlError("Private and internal network addresses are not allowed")

    netloc = host
    if ":" in host and not host.startswith("["):
        netloc = f"[{host}]"
    if parsed.port:
        netloc = f"{netloc}:{parsed.port}"

    path = parsed.path or "/"
    return urlunsplit(SplitResult(scheme, netloc, path, parsed.query, ""))


def is_public_ip(value: str) -> bool:
    address = ipaddress.ip_address(value)
    return not (
        address.is_private
        or address.is_loopback
        or address.is_link_local
        or address.is_multicast
        or address.is_reserved
        or address.is_unspecified
    )


async def validate_public_url(url: str, allow_private: bool = False) -> str:
    normalized = normalize_url(url)
    if allow_private:
        return normalized

    parsed = urlsplit(normalized)
    hostname = parsed.hostname
    assert hostname is not None

    try:
        literal = ipaddress.ip_address(hostname)
    except ValueError:
        literal = None
    if literal is not None:
        if not is_public_ip(str(literal)):
            raise UnsafeUrlError("Private and internal network addresses are not allowed")
        return normalized

    loop = asyncio.get_running_loop()
    try:
        records = await loop.getaddrinfo(
            hostname,
            parsed.port or (443 if parsed.scheme == "https" else 80),
            type=socket.SOCK_STREAM,
        )
    except socket.gaierror as exc:
        raise UnsafeUrlError(f"Hostname could not be resolved: {hostname}") from exc

    addresses = {record[4][0].split("%", 1)[0] for record in records}
    if not addresses:
        raise UnsafeUrlError(f"Hostname could not be resolved: {hostname}")
    if any(not is_public_ip(address) for address in addresses):
        raise UnsafeUrlError("Hostname resolves to a private or internal address")
    return normalized
