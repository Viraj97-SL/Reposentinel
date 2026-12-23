"""SSRF guard for outbound requests to URLs we did not choose ourselves.

The QA link checker fetches URLs taken from generated content while running
inside Railway's private network, next to the database. Without this check a
crafted link could be used to probe ``*.railway.internal`` or cloud metadata.
"""

from __future__ import annotations

import asyncio
import ipaddress
import socket
from urllib.parse import urlsplit

_ALLOWED_PORTS = {None, 80, 443}
# NAT64 embeds an IPv4 address, so it can smuggle a private one.
_NAT64 = ipaddress.ip_network("64:ff9b::/96")
_BLOCKED_SUFFIXES = (".internal", ".local", ".localhost")


async def is_public_url(url: str) -> bool:
    """True only if *url* is http(s) and every address it resolves to is public."""
    try:
        parts = urlsplit(url)
        host, port = parts.hostname, parts.port
    except ValueError:
        return False
    if parts.scheme not in ("http", "https") or not host or port not in _ALLOWED_PORTS:
        return False
    if parts.username or parts.password:
        return False
    if host == "localhost" or host.endswith(_BLOCKED_SUFFIXES):
        return False
    try:
        loop = asyncio.get_running_loop()
        infos = await loop.getaddrinfo(host, None, type=socket.SOCK_STREAM)
    except (OSError, UnicodeError, ValueError):  # UnicodeError: label over 63 chars
        return False
    return bool(infos) and all(_is_public_address(str(info[4][0])) for info in infos)


def _is_public_address(raw: str) -> bool:
    address = ipaddress.ip_address(raw)
    in_nat64 = address.version == 6 and address in _NAT64
    return address.is_global and not address.is_multicast and not in_nat64
