"""
Centralized Audit Detail Sanitization for TATTVA (Phase 12 P2).

Scrubs API keys, bearer tokens, session tokens, connector secrets, webhook
signatures, passwords, encryption material, and sensitive headers before
persisting audit events to SQLite.
"""
from __future__ import annotations

import json
import re
from typing import Any

_SENSITIVE_KEY_MARKERS = (
    "secret",
    "password",
    "passwd",
    "token",
    "api_key",
    "apikey",
    "authorization",
    "cookie",
    "signature",
    "private_key",
    "raw_body",
    "headers",
    "credential",
)

_STRING_SECRET_PATTERNS = (
    re.compile(r"AIza[0-9A-Za-z\-_]{10,}"),
    re.compile(r"Bearer\s+[A-Za-z0-9\-._~+/=]+", re.IGNORECASE),
    re.compile(r"whsec_[A-Za-z0-9\-_]{6,}"),
    re.compile(r"gcm:v\d+:[A-Za-z0-9\-_=]+"),
    re.compile(r"pbkdf2_sha256\$\d+\$[0-9a-f]+\$[0-9a-f]+", re.IGNORECASE),
    re.compile(r"\bv1=[0-9a-f]{32,}\b", re.IGNORECASE),
)

_MAX_STR_LEN = 1000
_MAX_DEPTH = 8


def _scrub_string(value: str) -> str:
    text = value
    for pat in _STRING_SECRET_PATTERNS:
        text = pat.sub("[REDACTED]", text)
    if len(text) > _MAX_STR_LEN:
        text = text[:_MAX_STR_LEN] + "...[TRUNCATED]"
    return text


def _is_sensitive_key(key: str) -> bool:
    low = key.strip().lower()
    return any(marker in low for marker in _SENSITIVE_KEY_MARKERS)


def _sanitize_value(val: Any, depth: int = 0) -> Any:
    if depth > _MAX_DEPTH:
        return "[TRUNCATED]"
    if val is None or isinstance(val, (bool, int, float)):
        return val
    if isinstance(val, bytes):
        return f"[BYTES:{len(val)}]"
    if isinstance(val, str):
        stripped = val.strip()
        if (stripped.startswith("{") and stripped.endswith("}")) or (
            stripped.startswith("[") and stripped.endswith("]")
        ):
            try:
                parsed = json.loads(stripped)
                return json.dumps(_sanitize_value(parsed, depth + 1), ensure_ascii=False)
            except Exception:
                pass
        return _scrub_string(val)
    if isinstance(val, dict):
        cleaned: dict[str, Any] = {}
        for k, v in val.items():
            key_str = str(k)
            if _is_sensitive_key(key_str):
                cleaned[key_str] = "[REDACTED]"
            else:
                cleaned[key_str] = _sanitize_value(v, depth + 1)
        return cleaned
    if isinstance(val, (list, tuple, set)):
        return [_sanitize_value(item, depth + 1) for item in list(val)[:50]]
    return _scrub_string(str(val))


def sanitize_audit_details(details: Any) -> dict[str, Any]:
    """Safely sanitize audit details into a JSON-serializable dict without secrets."""
    try:
        if details is None:
            return {}
        if isinstance(details, dict):
            res = _sanitize_value(details, 0)
            return res if isinstance(res, dict) else {"value": res}
        return {"value": _sanitize_value(details, 0)}
    except Exception:
        return {"sanitization_fallback": True}


def sanitize_audit_json(details: Any) -> str:
    """Return a sanitized JSON string ready for `audit_logs.details_json`."""
    try:
        return json.dumps(sanitize_audit_details(details), ensure_ascii=False)
    except Exception:
        return '{"sanitization_fallback": true}'
