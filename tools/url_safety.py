"""Fail-closed URL checks for browser-facing research tools."""

from __future__ import annotations

import ipaddress
import socket
from functools import lru_cache
from urllib.parse import parse_qsl, urlsplit


SENSITIVE_QUERY_PARTS = (
    "token", "key", "auth", "secret", "signature", "credential", "password", "session",
)


def validate_public_url(value: str, *, resolve_dns: bool = False) -> str:
    raw = str(value or "").strip()
    try:
        parsed = urlsplit(raw)
        if parsed.scheme not in {"http", "https"} or not parsed.hostname:
            raise ValueError("URL must use http(s) and include a hostname")
        if parsed.username or parsed.password:
            raise ValueError("credentialed URLs are prohibited")
        if parsed.port not in {None, 80, 443}:
            raise ValueError("non-standard URL ports are prohibited")
        host = parsed.hostname.lower().rstrip(".")
        if host in {"localhost", "metadata.google.internal"} or host.endswith(
            (".localhost", ".local", ".internal", ".lan", ".home", ".arpa")
        ):
            raise ValueError("local or internal hostname is prohibited")
        try:
            if not ipaddress.ip_address(host).is_global:
                raise ValueError("private or reserved IP is prohibited")
        except ValueError as exc:
            if "prohibited" in str(exc):
                raise
            if "." not in host:
                raise ValueError("hostname must be a public domain") from None
        if any(
            any(marker in key.lower() for marker in SENSITIVE_QUERY_PARTS)
            for key, _ in parse_qsl(parsed.query, keep_blank_values=True)
        ):
            raise ValueError("credential-like URL query is prohibited")
        if resolve_dns:
            _assert_global_dns(host)
        return raw
    except (TypeError, ValueError) as exc:
        if isinstance(exc, ValueError) and str(exc):
            raise
        raise ValueError("invalid URL") from None


@lru_cache(maxsize=256)
def _assert_global_dns(host: str) -> None:
    try:
        addresses = {row[4][0] for row in socket.getaddrinfo(host, None, type=socket.SOCK_STREAM)}
    except OSError as exc:
        raise ValueError("hostname resolution failed") from exc
    if not addresses:
        raise ValueError("hostname did not resolve")
    if any(not ipaddress.ip_address(address).is_global for address in addresses):
        raise ValueError("hostname resolves to a private or reserved address")


def install_navigation_guard(page) -> None:
    """Abort unsafe top-level and iframe navigations before they are requested."""
    def guard(route, request):
        try:
            if request.is_navigation_request():
                validate_public_url(request.url, resolve_dns=True)
            route.continue_()
        except ValueError:
            route.abort("blockedbyclient")

    page.route("**/*", guard)


def assert_final_page_url(page) -> str:
    return validate_public_url(str(page.url or ""), resolve_dns=True)
