"""Deterministic secret / OTP redaction for MCP tool outputs.

Every tool result that is about to enter LLM context (or an API response)
must pass through :func:`redact_text` / :func:`redact_payload` so provider
keys, tokens, private keys, credential-bearing URLs, key-value secrets and
contextual one-time codes never leak downstream.

Design notes:
* Fail-closed but precise: distinctive secret prefixes, credential URLs,
  ``KEY=value`` / JSON ``"key": "value"`` assignments and private-key blocks
  are always redacted.
* OTPs are redacted *only* when a verification-code keyword is adjacent to a
  4-8 digit code, so ordinary numeric IDs, ports, timestamps and line numbers
  are never broken.
* Structured dicts/lists keep their shape: sensitive values are replaced by
  an explicit tag string, all other values are redacted recursively.
"""

from __future__ import annotations

import copy
import dataclasses
import enum
import re
from typing import Any

REDACTED_SECRET = "[REDACTED:SECRET]"
REDACTED_OTP = "[REDACTED:OTP]"

# ---------------------------------------------------------------------------
# Text patterns
# ---------------------------------------------------------------------------

_PRIVATE_KEY_RE = re.compile(
    r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----[\s\S]*?-----END [A-Z0-9 ]*PRIVATE KEY-----"
)
# Truncated / unterminated private key: fail closed and redact to end of text.
_PRIVATE_KEY_OPEN_RE = re.compile(r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----[\s\S]*$")

_JWT_RE = re.compile(
    r"(?<![A-Za-z0-9_-])eyJ[A-Za-z0-9_-]{4,}(?:\.[A-Za-z0-9_-]{4,}){2}(?![A-Za-z0-9_-])"
)

_PROVIDER_KEY_RE = re.compile(
    r"(?<![A-Za-z0-9_-])(?:"
    r"sk-[A-Za-z0-9_\-]{6,}"
    r"|sk_(?:live|test)_[A-Za-z0-9]{6,}"
    r"|ghp_[A-Za-z0-9]{6,}"
    r"|gho_[A-Za-z0-9]{6,}"
    r"|ghu_[A-Za-z0-9]{6,}"
    r"|ghs_[A-Za-z0-9]{6,}"
    r"|github_pat_[A-Za-z0-9_]{6,}"
    r"|xox[bpras]-[A-Za-z0-9\-]{6,}"
    r"|AIza[A-Za-z0-9_\-]{8,}"
    r")"
)

# scheme://[user]:password@host  ->  keep scheme/user/host, redact password.
_DB_URL_RE = re.compile(
    r"(?i)\b((?:postgres(?:ql)?|redis|rediss|bolt|neo4j|mongodb(?:\+srv)?|mysql|amqp)://[^:\s/@]*:)"
    r"([^@\s/]+)(@)"
)
_GENERIC_CRED_URL_RE = re.compile(
    r"(?i)\b([A-Za-z][A-Za-z0-9+.\-]*://[^:\s/@]+:)([^@\s/]+)(@)"
)

_BEARER_RE = re.compile(r"(?i)\b(Bearer\s+)([A-Za-z0-9._\-+/=]{6,})")
_BASIC_RE = re.compile(r"(?i)\b(Basic\s+)([A-Za-z0-9+/=]{6,})")

_SECRET_KV_NAMES = (
    "aws_secret_access_key",
    "client_secret",
    "access_token",
    "refresh_token",
    "private_key",
    "auth_token",
    "session_token",
    "api_key",
    "apikey",
    "password",
    "passwd",
    "secret_key",
    "secret",
    "token",
    "pwd",
    # camelCase / hyphen variants commonly seen in JSON payloads
    "apiKey",
    "accessToken",
    "refreshToken",
    "privateKey",
    "clientSecret",
    "authToken",
    "sessionToken",
    "api-key",
    "access-token",
    "refresh-token",
    "private-key",
    "client-secret",
    "auth-token",
)
_SECRET_KV_ALT = "|".join(re.escape(n) for n in _SECRET_KV_NAMES)
# Optional single word prefix ending in "_" (e.g. db_password, app_secret)
# but no arbitrary suffix, so token_count / secretary stay intact.
_KV_NAME = r"(?:[A-Za-z][A-Za-z0-9]*_)?(?:" + _SECRET_KV_ALT + r")"

_KV_QUOTED_RE = re.compile(
    r"(?P<prefix>(?<![A-Za-z0-9])(?:\"|')?" + _KV_NAME + r"(?:\"|')?\s*[:=]\s*)"
    r"(?P<q>[\"'])(?P<val>[^\"']*?)(?P=q)",
    re.IGNORECASE,
)
_KV_UNQUOTED_RE = re.compile(
    r"(?P<prefix>(?<![A-Za-z0-9])(?:\"|')?" + _KV_NAME + r"(?:\"|')?\s*[:=]\s*)"
    r"(?P<val>[^\s,\"'\]};>&]+)",
    re.IGNORECASE,
)

# OTP keywords (English + Persian "code tayeed"). Separators may be space,
# hyphen or underscore (verification_code, one-time, ...).
_OTP_KEYWORD = (
    r"(?:otp(?:[\s_-]*(?:code|passcode|password))?"
    r"|one[\s_-]*time(?:[\s_-]*(?:code|password|passcode))?"
    r"|verification[\s_-]*code"
    r"|verify[\s_-]*code"
    r"|2fa(?:[\s_-]*code)?"
    r"|two[\s_-]*factor(?:[\s_-]*code)?"
    r"|2[\s_-]*factor(?:[\s_-]*code)?"
    r"|mfa(?:[\s_-]*code)?"
    r"|passcode"
    r"|کد[\s‌]*(?:تایید|تأیید|تائید)"
    r"|کد[\s‌]*یکبار[\s‌]*مصرف"
    r"|رمز[\s‌]*یکبار[\s‌]*مصرف)"
)
_OTP_CODE = r"(?:\d{4,8}|\d{2,4}(?:[- ]\d{2,4})+)"
_OTP_NOT_CONTINUATION = r"(?!\d)(?!-\d)(?!:\d)(?!\.\d)"
# Only short filler (copulas/articles/prepositions) may sit between a keyword
# and its code. This keeps "OTP ... port 8000"-style ordinary numbers intact
# while still matching canonical phrasings like "Your OTP is 123456".
_OTP_FILLER_WORDS = (
    r"(?:is|are|was|your|yours|the|a|an|for|to|enter|use|using|valid|verify|via|on"
    r"|that|sent|generated|code|number|this|please|phone|email|device|message|text"
    r"|authentication|verification"
    r"|has|have|been|will|be)"
)
_OTP_SEPARATORS = r"[\s:=\-–—#()\[\]\"'`]*"
_OTP_MID = (
    _OTP_SEPARATORS
    + r"(?:(?:"
    + _OTP_FILLER_WORDS
    + r"|[\u0600-\u06FF]+)"
    + _OTP_SEPARATORS
    + r"){0,5}"
)

_OTP_BEFORE_RE = re.compile(
    r"(?<![A-Za-z0-9])(?P<kw>" + _OTP_KEYWORD + r")"
    r"(?P<mid>" + _OTP_MID + r")"
    r"(?<!\d)(?P<code>" + _OTP_CODE + r")" + _OTP_NOT_CONTINUATION,
    re.IGNORECASE,
)
_OTP_AFTER_RE = re.compile(
    r"(?<!\d)(?<!-\d)(?P<code>" + _OTP_CODE + r")" + _OTP_NOT_CONTINUATION
    + r"(?P<mid>" + _OTP_MID + r")(?P<kw>" + _OTP_KEYWORD + r")",
    re.IGNORECASE,
)
_ORDINARY_PRECEDING_WORDS = {"port", "line", "pid", "timestamp", "year", "status", "zip"}
_DATE_LIKE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")

_EMPTY_VALUES = {"", "null", "none", "true", "false", "~"}


def _otp_code_is_valid(code: str) -> bool:
    digits = re.sub(r"[^\d]", "", code)
    if not (4 <= len(digits) <= 8):
        return False
    if _DATE_LIKE_RE.match(code.strip()):
        return False
    return True


def _preceded_by_ordinary_marker(match: "re.Match[str]") -> bool:
    prefix = match.string[: match.start("code")]
    words = re.findall(r"[A-Za-z]+", prefix.lower())
    return bool(words) and words[-1] in _ORDINARY_PRECEDING_WORDS


def _sub_otp_before(match: "re.Match[str]") -> str:
    code = match.group("code")
    if not _otp_code_is_valid(code) or _preceded_by_ordinary_marker(match):
        return match.group(0)
    return f"{match.group('kw')}{match.group('mid')}{REDACTED_OTP}"


def _sub_otp_after(match: "re.Match[str]") -> str:
    code = match.group("code")
    if not _otp_code_is_valid(code) or _preceded_by_ordinary_marker(match):
        return match.group(0)
    return f"{REDACTED_OTP}{match.group('mid')}{match.group('kw')}"


def _sub_kv_quoted(match: "re.Match[str]") -> str:
    val = match.group("val")
    if val.strip().lower() in _EMPTY_VALUES:
        return match.group(0)
    q = match.group("q")
    return f"{match.group('prefix')}{q}{REDACTED_SECRET}{q}"


def _sub_kv_unquoted(match: "re.Match[str]") -> str:
    val = match.group("val")
    if val.strip().lower() in _EMPTY_VALUES:
        return match.group(0)
    if val == REDACTED_SECRET or val == REDACTED_OTP or val.startswith("[REDACTED:"):
        return match.group(0)
    # Trailing sentence punctuation is not part of the secret value.
    trailing = ""
    while val and val[-1] in ".)":
        trailing = val[-1] + trailing
        val = val[:-1]
    if not val or val.strip().lower() in _EMPTY_VALUES:
        return match.group(0)
    return f"{match.group('prefix')}{REDACTED_SECRET}{trailing}"


def redact_text(text: str) -> str:
    """Redact secrets and contextual OTPs from a single string."""
    if not isinstance(text, str) or not text:
        return text  # type: ignore[return-value]
    out = text
    out = _PRIVATE_KEY_RE.sub(REDACTED_SECRET, out)
    out = _PRIVATE_KEY_OPEN_RE.sub(REDACTED_SECRET, out)
    out = _JWT_RE.sub(REDACTED_SECRET, out)
    out = _PROVIDER_KEY_RE.sub(REDACTED_SECRET, out)
    out = _DB_URL_RE.sub(r"\1" + REDACTED_SECRET + r"\3", out)
    out = _GENERIC_CRED_URL_RE.sub(r"\1" + REDACTED_SECRET + r"\3", out)
    out = _BEARER_RE.sub(r"\1" + REDACTED_SECRET, out)
    out = _BASIC_RE.sub(r"\1" + REDACTED_SECRET, out)
    out = _KV_QUOTED_RE.sub(_sub_kv_quoted, out)
    out = _KV_UNQUOTED_RE.sub(_sub_kv_unquoted, out)
    out = _OTP_BEFORE_RE.sub(_sub_otp_before, out)
    out = _OTP_AFTER_RE.sub(_sub_otp_after, out)
    return out


# ---------------------------------------------------------------------------
# Structured payload redaction
# ---------------------------------------------------------------------------

_SENSITIVE_KEY_EXACT = {
    "password",
    "passwd",
    "pwd",
    "secret",
    "client_secret",
    "secret_key",
    "aws_secret_access_key",
    "api_key",
    "apikey",
    "access_token",
    "refresh_token",
    "auth_token",
    "session_token",
    "private_key",
    "token",
}
_SENSITIVE_KEY_SUFFIXES = (
    "_password",
    "_passwd",
    "_secret",
    "_client_secret",
    "_api_key",
    "_apikey",
    "_access_token",
    "_refresh_token",
    "_private_key",
    "_auth_token",
    "_session_token",
)
_OTP_KEY_EXACT = {
    "otp",
    "otp_code",
    "verification_code",
    "verify_code",
    "one_time_code",
    "one_time_password",
    "one_time_passcode",
    "totp",
    "passcode",
    "mfa",
    "mfa_code",
    "2fa",
    "2fa_code",
    "two_factor_code",
    "confirmation_code",
}
_OTP_KEY_SUFFIXES = (
    "_otp",
    "_otp_code",
    "_verification_code",
    "_passcode",
    "_one_time_code",
    "_one_time_password",
)


def _normalize_key(key: Any) -> str:
    raw = str(key).strip().strip("\"'")
    snake = re.sub(r"(?<=[a-z0-9])(?=[A-Z])", "_", raw)
    snake = re.sub(r"(?<=[A-Z])(?=[A-Z][a-z])", "_", snake)
    snake = snake.lower().replace("-", "_").replace(" ", "_")
    snake = re.sub(r"_+", "_", snake)
    return snake.strip("_")


def _is_sensitive_key(normalized: str) -> bool:
    if normalized in _SENSITIVE_KEY_EXACT:
        return True
    return any(normalized.endswith(suffix) for suffix in _SENSITIVE_KEY_SUFFIXES)


def _is_otp_key(normalized: str) -> bool:
    if normalized in _OTP_KEY_EXACT:
        return True
    return any(normalized.endswith(suffix) for suffix in _OTP_KEY_SUFFIXES)


def _redact_value_for_key(key: Any, value: Any, depth: int, seen: frozenset) -> Any:
    if value is None or (isinstance(value, str) and value == ""):
        return value
    normalized = _normalize_key(key)
    if _is_otp_key(normalized):
        return REDACTED_OTP
    if _is_sensitive_key(normalized):
        return REDACTED_SECRET
    return redact_payload(value, _depth=depth + 1, _seen=seen)


def redact_payload(obj: Any, _depth: int = 0, _seen: frozenset | None = None) -> Any:
    """Recursively redact secrets from dicts/lists/strings (and tuples/objects)."""
    if isinstance(obj, str):
        return redact_text(obj)
    if isinstance(obj, (bytes, bytearray)):
        try:
            decoded = bytes(obj).decode("utf-8")
        except Exception:
            return obj
        redacted = redact_text(decoded)
        return redacted.encode("utf-8") if isinstance(obj, bytes) else bytearray(redacted.encode("utf-8"))
    if obj is None or isinstance(obj, (bool, int, float)):
        return obj
    if _depth > 50:
        return obj

    seen = _seen if _seen is not None else frozenset()

    if isinstance(obj, dict):
        oid = id(obj)
        if oid in seen:
            return obj
        next_seen = seen | {oid}
        cleaned: dict[Any, Any] = {}
        for k, v in obj.items():
            new_key = redact_text(k) if isinstance(k, str) else k
            cleaned[new_key] = _redact_value_for_key(k, v, _depth, next_seen)
        return cleaned

    if isinstance(obj, list):
        oid = id(obj)
        if oid in seen:
            return obj
        next_seen = seen | {oid}
        return [redact_payload(v, _depth=_depth + 1, _seen=next_seen) for v in obj]

    if isinstance(obj, tuple):
        return tuple(redact_payload(v, _depth=_depth + 1, _seen=seen) for v in obj)

    if isinstance(obj, (set, frozenset)):
        return type(obj)(redact_payload(v, _depth=_depth + 1, _seen=seen) for v in obj)

    # Generic objects (e.g. MCP content items returned as objects): preserve
    # the type, redact attribute values / model fields recursively.
    if isinstance(obj, enum.Enum) or callable(obj) or isinstance(obj, type):
        return obj

    # Pydantic models: round-trip through model_dump/model_validate.
    model_dump = getattr(type(obj), "model_dump", None)
    if callable(model_dump):
        try:
            dumped = obj.model_dump()
            redacted_dump = redact_payload(dumped, _depth=_depth + 1, _seen=seen)
            return type(obj).model_validate(redacted_dump)
        except Exception:
            pass  # fall through to generic handling

    if dataclasses.is_dataclass(obj) and not isinstance(obj, type):
        try:
            updates = {
                f.name: _redact_value_for_key(f.name, getattr(obj, f.name), _depth, seen)
                for f in dataclasses.fields(obj)
            }
            return dataclasses.replace(obj, **updates)
        except Exception:
            pass

    if hasattr(obj, "__dict__"):
        try:
            clone = copy.copy(obj)
            new_vars = {
                k: _redact_value_for_key(k, v, _depth, seen)
                for k, v in vars(obj).items()
            }
            vars(clone).clear()
            vars(clone).update(new_vars)
            return clone
        except Exception:
            return obj

    return obj


__all__ = [
    "REDACTED_OTP",
    "REDACTED_SECRET",
    "redact_payload",
    "redact_text",
]
