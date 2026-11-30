"""SSRF protection for URL ingestion.

`validate_public_url` resolves the host and rejects any address that is not a
public, routable unicast address. The fetcher must connect to one of the returned
addresses (not re-resolve the name) to avoid DNS-rebinding between check and use.
"""

import ipaddress
import socket
from collections.abc import Callable
from urllib.parse import urlsplit

from app.core.exceptions import BadRequestError

ALLOWED_SCHEMES = frozenset({"http", "https"})
ALLOWED_PORTS = frozenset({80, 443})

Resolver = Callable[[str], list[str]]


def system_resolver(host: str) -> list[str]:
    infos = socket.getaddrinfo(host, None, type=socket.SOCK_STREAM)
    return [str(info[4][0]) for info in infos]


def is_public_address(address: str) -> bool:
    ip = ipaddress.ip_address(address)
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        ip = ip.ipv4_mapped
    return not (
        ip.is_private
        or ip.is_loopback
        or ip.is_link_local
        or ip.is_multicast
        or ip.is_reserved
        or ip.is_unspecified
    )


def _unsafe(message: str) -> BadRequestError:
    return BadRequestError(message, code="UNSAFE_URL")


def validate_public_url(url: str, resolver: Resolver = system_resolver) -> list[str]:
    """Return the validated public IP addresses for `url`, or raise BadRequestError."""
    try:
        parts = urlsplit(url)
        port = parts.port
    except ValueError as exc:
        raise _unsafe("URL is malformed") from exc

    if parts.scheme not in ALLOWED_SCHEMES:
        raise _unsafe("Only http and https URLs are allowed")
    if not parts.hostname:
        raise _unsafe("URL must include a host")
    if parts.username or parts.password:
        raise _unsafe("URLs with embedded credentials are not allowed")

    effective_port = port or (443 if parts.scheme == "https" else 80)
    if effective_port not in ALLOWED_PORTS:
        raise _unsafe("Only ports 80 and 443 are allowed")

    host = parts.hostname
    try:
        addresses = [host] if _is_ip_literal(host) else resolver(host)
    except OSError as exc:
        raise _unsafe("Host could not be resolved") from exc

    if not addresses:
        raise _unsafe("Host could not be resolved")
    if not all(is_public_address(addr) for addr in addresses):
        raise _unsafe("URL resolves to a private or reserved address")
    return addresses


def _is_ip_literal(host: str) -> bool:
    try:
        ipaddress.ip_address(host)
    except ValueError:
        return False
    return True
