"""
Immutable audit models and argument sanitization for AZARK OS tool execution (AZK-R7).
"""

from __future__ import annotations

from datetime import datetime, timezone
from enum import Enum
from typing import Any, Dict, Optional
from uuid import UUID, uuid4

from pydantic import BaseModel, Field

from core.security.execution_context import RESERVED_AUTH_FIELDS

SENSITIVE_KEY_FRAGMENTS = (
    "token",
    "secret",
    "password",
    "passwd",
    "api_key",
    "apikey",
    "authorization",
    "cookie",
    "credential",
    "private_key",
    "dsn",
)

MAX_AUDIT_STRING_LENGTH = 512


class ToolAuditOutcome(str, Enum):
    """Canonical outcome classifications for every tool invocation."""

    ALLOWED = "ALLOWED"
    BLOCKED_POLICY = "BLOCKED_POLICY"
    BLOCKED_INJECTION = "BLOCKED_INJECTION"
    FAILED_EXECUTION = "FAILED_EXECUTION"


def sanitize_tool_arguments(value: Any, *, _depth: int = 0) -> Any:
    """
    Recursively masks sensitive keys and truncates oversized payloads so audit logs
    never leak credentials or bloat persistent storage.
    """
    if _depth > 6:
        return "<TRUNCATED_DEPTH>"

    if isinstance(value, dict):
        sanitized: Dict[str, Any] = {}
        for raw_key, raw_val in value.items():
            key_str = str(raw_key)
            lower_key = key_str.lower()
            if key_str in RESERVED_AUTH_FIELDS:
                sanitized[key_str] = "***REDACTED_RESERVED***"
            elif any(frag in lower_key for frag in SENSITIVE_KEY_FRAGMENTS):
                sanitized[key_str] = "***REDACTED***"
            else:
                sanitized[key_str] = sanitize_tool_arguments(raw_val, _depth=_depth + 1)
        return sanitized

    if isinstance(value, (list, tuple)):
        return [sanitize_tool_arguments(item, _depth=_depth + 1) for item in value[:50]]

    if isinstance(value, str):
        if len(value) > MAX_AUDIT_STRING_LENGTH:
            return f"{value[:MAX_AUDIT_STRING_LENGTH]}...<TRUNCATED:{len(value)}>"
        return value

    if isinstance(value, (int, float, bool)) or value is None:
        return value

    text = str(value)
    if len(text) > MAX_AUDIT_STRING_LENGTH:
        return f"{text[:MAX_AUDIT_STRING_LENGTH]}...<TRUNCATED:{len(text)}>"
    return text


class ToolExecutionAuditEvent(BaseModel):
    """Immutable audit record emitted on every BaseTool.execute() boundary crossing."""

    event_id: UUID = Field(default_factory=uuid4)
    timestamp: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))
    task_id: str = Field(default="unscoped")
    action_id: str = Field(default="unscoped")
    tool_name: str
    risk_level: str
    outcome: ToolAuditOutcome
    requires_human_approval: bool = False
    approval_grant_id: Optional[str] = None
    action_fingerprint: Optional[str] = None
    latency_ms: float = 0.0
    sanitized_args: Dict[str, Any] = Field(default_factory=dict)
    evidence_summary: Optional[str] = None
    error_message: Optional[str] = None
