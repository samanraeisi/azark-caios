"""Centralized sensitive-data redaction for AZARK OS event logs, WS streams, and memory writes."""

from __future__ import annotations

import re
from typing import Any

REDACTED = "[REDACTED]"

_SENSITIVE_KEY_TOKENS = (
    "password",
    "passwd",
    "secret",
    "token",
    "api_key",
    "apikey",
    "authorization",
    "cookie",
    "private_key",
    "access_key",
    "client_secret",
    "credential",
    "keystore",
)

_SECRET_PATTERNS = (
    re.compile(r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----[\s\S]*?-----END [A-Z0-9 ]*PRIVATE KEY-----"),
    re.compile(r"(?i)\bBearer\s+[A-Za-z0-9._\-+/=]{8,}"),
    re.compile(r"\b(?:sk-[A-Za-z0-9_\-]{16,}|ghp_[A-Za-z0-9]{20,}|AIza[0-9A-Za-z\-_]{20,})\b"),
    re.compile(r"(?i)\b((?:postgres(?:ql)?|redis|bolt|neo4j|mongodb|mysql)://[^:\s/@]+:)([^@\s/]+)(@)"),
)


def _is_sensitive_key(key: Any) -> bool:
    low = str(key).strip().lower()
    return any(tok in low for tok in _SENSITIVE_KEY_TOKENS)


def redact_string(value: str, max_len: int = 2000) -> str:
    out = value
    for idx, pat in enumerate(_SECRET_PATTERNS):
        if idx == 3:
            out = pat.sub(r"\1" + REDACTED + r"\3", out)
        else:
            out = pat.sub(REDACTED, out)
    if max_len > 0 and len(out) > max_len:
        return out[:max_len] + "...[TRUNCATED]"
    return out


def redact_sensitive_data(obj: Any, *, max_str_len: int = 2000, _depth: int = 0) -> Any:
    """Recursively scrubs secrets, credentials, and private keys from arbitrary event payloads."""
    if _depth > 8:
        return "[MAX_DEPTH]"
    if isinstance(obj, str):
        return redact_string(obj, max_len=max_str_len)
    if isinstance(obj, dict):
        cleaned = {}
        for k, v in obj.items():
            if _is_sensitive_key(k):
                cleaned[k] = REDACTED
            else:
                cleaned[k] = redact_sensitive_data(v, max_str_len=max_str_len, _depth=_depth + 1)
        return cleaned
    if isinstance(obj, list):
        return [redact_sensitive_data(v, max_str_len=max_str_len, _depth=_depth + 1) for v in obj]
    if isinstance(obj, tuple):
        return tuple(redact_sensitive_data(v, max_str_len=max_str_len, _depth=_depth + 1) for v in obj)
    return obj
