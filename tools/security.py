"""Small, shared redaction boundary for evidence, saved cases and run records."""

from __future__ import annotations

import re
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

_SENSITIVE_KEYS = re.compile(
    r"^(?:authorization|proxy[-_]authorization|cookie|set[-_]cookie|x[-_]api[-_]key|"
    r"api[-_]?key|access[-_]?token|refresh[-_]?token|token|secret|client[-_]?secret|"
    r"password|passwd|signature|sig|credential|credentials|code|state)$",
    re.I,
)
_URL = re.compile(r"https?://[^\s<>\"'`\)\]\}]+", re.I)
_INLINE_DATA = re.compile(r"data:[^\s\"']+;base64,[A-Za-z0-9+/=]+", re.I)
_HEADER = re.compile(r"(?i)\b(?:authorization|proxy-authorization|x-api-key|cookie|set-cookie)\s*[:=]\s*[^\r\n]+")
_BEARER = re.compile(r"(?i)\b(?:bearer|basic)\s+[A-Za-z0-9._~+/=-]{8,}")
_META_SECRET = re.compile(r"(?i)meta\[(?:authorization|cookie|token|api[_-]?key|secret|password)\]\s*:\s*[^\r\n]+")
_ASSIGNMENT = re.compile(
    r"(?i)[\"']?\b(?:x-)?(?:api[_-]?key|access[_-]?token|refresh[_-]?token|token|secret|"
    r"password|passwd|signature|sig|auth|credential|code)\b[\"']?\s*[:=]\s*"
    r"(?:[\"'][^\"']+[\"']|[^\s&;,}]+)"
)
_JWT = re.compile(r"eyJ[A-Za-z0-9_-]{10,}\.eyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]+")
_KEY = re.compile(r"\b(?:sk-[A-Za-z0-9_-]{8,}|sb_(?:secret|publishable)_[A-Za-z0-9_-]+)\b")


def safe_url(value: str, *, keep_public_query: bool = False) -> str:
    """Keep only scheme, host and path for evidence URLs; never keep userinfo."""
    raw = str(value or "").strip()
    try:
        parts = urlsplit(raw)
        if parts.scheme.lower() not in {"http", "https"} or not parts.hostname:
            return "[redacted-url]" if "://" in raw or raw.startswith("data:") else raw
        host = parts.hostname.lower()
        if ":" in host and not host.startswith("["):
            host = f"[{host}]"
        if parts.port:
            host = f"{host}:{parts.port}"
        query = ""
        if keep_public_query:
            query = urlencode([
                (key, val) for key, val in parse_qsl(parts.query, keep_blank_values=True)
                if not _SENSITIVE_KEYS.fullmatch(key) and not re.search(
                    r"(?i)(?:key|token|secret|auth|signature|signed|session|credential|password|code|state)", key
                )
            ])
        return urlunsplit((parts.scheme.lower(), host, parts.path, query, ""))
    except (ValueError, UnicodeError):
        return "[redacted-url]"


def redact_text(value: object) -> str:
    text = str(value or "")
    text = _INLINE_DATA.sub("[redacted-inline-data]", text)
    text = _URL.sub(lambda m: safe_url(m.group(0).rstrip(".,;:!?")) +
                    m.group(0)[len(m.group(0).rstrip(".,;:!?")):], text)
    text = _HEADER.sub("[redacted-header]", text)
    text = _META_SECRET.sub("[redacted-meta]", text)
    text = _ASSIGNMENT.sub("[redacted-credential]", text)
    text = _BEARER.sub("[redacted-credential]", text)
    text = _JWT.sub("[redacted-jwt]", text)
    return _KEY.sub("[redacted-key]", text)


def redact_data(value: object) -> object:
    """Recursively redact strings and credential-shaped fields before persistence."""
    if isinstance(value, str):
        return redact_text(value)
    if isinstance(value, list):
        return [redact_data(item) for item in value]
    if isinstance(value, tuple):
        return [redact_data(item) for item in value]
    if isinstance(value, dict):
        return {
            str(key): "[redacted]" if _SENSITIVE_KEYS.fullmatch(str(key)) else redact_data(item)
            for key, item in value.items()
        }
    return value
