"""
Strict SSRF & DNS-Rebinding Protection for External Connectors (Phase 10 + 10.1).
"""
from __future__ import annotations

import ipaddress
import socket
from typing import Callable
from urllib.parse import urlparse, urlunparse


class SSRFError(ValueError):
    """Raised when a destination URL violates HTTPS, port, IP, or DNS-rebinding security rules."""


_BLOCKED_HOSTNAMES = {
    "localhost",
    "localhost.localdomain",
    "metadata.google.internal",
    "metadata.goog",
    "169.254.169.254",
}

ALLOWED_HTTPS_PORTS = frozenset({443, 8443})


def _is_disallowed_ip(ip_str: str) -> bool:
    clean = ip_str.split("%", 1)[0]
    ip = ipaddress.ip_address(clean)
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        if _is_disallowed_ip(str(ip.ipv4_mapped)):
            return True
    return (
        ip.is_private
        or ip.is_loopback
        or ip.is_link_local
        or ip.is_multicast
        or ip.is_reserved
        or ip.is_unspecified
        or not ip.is_global
    )


def validate_https_destination(
    url: str,
    resolver: Callable[..., list] | None = None,
    allowed_ports: frozenset[int] = ALLOWED_HTTPS_PORTS,
) -> tuple[str, list[str]]:
    """
    Validate an external webhook/API URL:
    - Enforces `https://` scheme and non-empty host
    - Rejects embedded credentials (`user:pass@host`) and unsafe ports
    - Blocks localhost, metadata hostnames, and private/loopback/link-local/reserved IPv4 & IPv6
    - Resolves DNS (AF_UNSPEC) and verifies EVERY returned IP is globally routable
    Returns `(normalized_url, validated_ips)`.
    """
    parsed = urlparse((url or "").strip())
    if parsed.scheme.lower() != "https":
        raise SSRFError("Only HTTPS destinations are permitted.")
    if not parsed.hostname:
        raise SSRFError("Destination URL must include a valid hostname.")
    if parsed.username or parsed.password:
        raise SSRFError("Embedded credentials in destination URLs are forbidden.")

    port = parsed.port or 443
    if port not in allowed_ports:
        raise SSRFError(f"Destination port {port} is not in allowed HTTPS ports {sorted(allowed_ports)}.")

    host = parsed.hostname.lower().rstrip(".")
    if host in _BLOCKED_HOSTNAMES or host.endswith(".local") or host.endswith(".internal"):
        raise SSRFError(f"Destination host '{host}' is blocked.")

    try:
        ipaddress.ip_address(host)
        if _is_disallowed_ip(host):
            raise SSRFError(f"Destination IP '{host}' is not globally routable.")
        return parsed.geturl(), [host]
    except ValueError:
        pass

    resolve_fn = resolver or socket.getaddrinfo
    try:
        infos = resolve_fn(host, port, type=socket.SOCK_STREAM)
    except OSError as exc:
        raise SSRFError(f"DNS resolution failed for '{host}': {exc}") from exc

    ips: list[str] = []
    for info in infos:
        sockaddr = info[4]
        ip_str = str(sockaddr[0])
        if _is_disallowed_ip(ip_str):
            raise SSRFError(
                f"DNS resolved '{host}' to disallowed IP '{ip_str}' (SSRF/rebinding blocked)."
            )
        if ip_str not in ips:
            ips.append(ip_str)

    if not ips:
        raise SSRFError(f"No valid public IP addresses resolved for '{host}'.")

    return parsed.geturl(), ips


def build_pinned_request_target(
    normalized_url: str,
    validated_ips: list[str],
) -> tuple[str, str, str]:
    """
    Pin the HTTP request to the first validated IP address so the HTTP client cannot
    independently re-resolve DNS (eliminating TOCTOU DNS-rebinding).
    Returns `(pinned_url, host_header, sni_hostname)`.
    """
    if not validated_ips:
        raise SSRFError("No validated IP address available for pinned connection.")
    parsed = urlparse(normalized_url)
    orig_host = parsed.hostname or ""
    port = parsed.port or 443
    host_header = orig_host if parsed.port is None else f"{orig_host}:{port}"

    ip_str = validated_ips[0]
    ip_obj = ipaddress.ip_address(ip_str)
    ip_netloc = f"[{ip_str}]" if isinstance(ip_obj, ipaddress.IPv6Address) else ip_str
    pinned_netloc = ip_netloc if parsed.port is None else f"{ip_netloc}:{port}"

    pinned_url = urlunparse(
        (
            parsed.scheme,
            pinned_netloc,
            parsed.path or "/",
            parsed.params,
            parsed.query,
            "",
        )
    )
    return pinned_url, host_header, orig_host
