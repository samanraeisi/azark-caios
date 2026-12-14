"""
Unified Fail-Closed API & WebSocket Authentication Boundary (AZK-R11A-API-AUTH-BOUNDARY-01).

Enforces:
- Strict RBAC hierarchy: READ (10) < OPERATOR (20) < ADMIN (30)
- Separate WebSocket Edge telemetry credential (EDGE_AUTH_TOKEN), never accepted on HTTP
- Runtime environment lookup (no import-time secret caching)
- Constant-time UTF-8 byte comparison via hmac.compare_digest
- Strict rejection of empty, short (<16 chars), placeholder, legacy default, or duplicate keys
- Pre-accept WebSocket Origin allowlist + Edge token verification
"""

from __future__ import annotations

import hmac
import logging
import os
import re
from dataclasses import dataclass
from enum import IntEnum
from typing import Dict, List, Optional, Set, Tuple

from fastapi import Header, HTTPException, Request, WebSocket, WebSocketDisconnect, status

logger = logging.getLogger("AZARK.Security.APIAuth")

MIN_KEY_LENGTH = 16

ENV_VIEWER_KEY = "AZARK_VIEWER_KEY"
ENV_OPERATOR_KEY = "AZARK_API_KEY"
ENV_ADMIN_KEY = "AZARK_ADMIN_KEY"
ENV_EDGE_TOKEN = "EDGE_AUTH_TOKEN"
ENV_ALLOWED_ORIGINS = "AZARK_ALLOWED_ORIGINS"
ENV_TENANT_ID = "AZARK_TENANT_ID"
ENV_PRINCIPAL_IDS = {
    "admin": "AZARK_ADMIN_PRINCIPAL_ID",
    "operator": "AZARK_OPERATOR_PRINCIPAL_ID",
    "viewer": "AZARK_VIEWER_PRINCIPAL_ID",
}
_IDENTITY_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$")

DEFAULT_ALLOWED_ORIGINS: Tuple[str, ...] = (
    "http://localhost:3000",
    "http://127.0.0.1:3000",
)

REJECTED_PREFIXES: Tuple[str, ...] = (
    "azark-dev-",
    "dev_secret_",
    "change_me",
    "changeme",
    "placeholder",
    "your_",
)

REJECTED_EXACT_LOWER: Set[str] = {
    "change_me",
    "changeme",
    "placeholder",
    "secret",
    "password",
    "replace_me",
    "your_key_here",
    "test",
    "admin",
    "operator",
    "viewer",
    "none",
    "null",
    "undefined",
}


class Role(IntEnum):
    READ = 10
    OPERATOR = 20
    ADMIN = 30


@dataclass(frozen=True)
class AuthPrincipal:
    role: Role
    actor: str
    credential_source: str
    principal_id: Optional[str] = None
    tenant_id: Optional[str] = None


def get_runtime_tenant_id() -> str:
    """Returns the validated tenant scope for this single-tenant runtime."""
    tenant_id = os.getenv(ENV_TENANT_ID, "local").strip()
    if not _IDENTITY_PATTERN.fullmatch(tenant_id):
        raise RuntimeError(f"{ENV_TENANT_ID} must be a non-empty identifier.")
    return tenant_id


def _constant_time_equals(provided: str, expected: str) -> bool:
    """Performs constant-time comparison over UTF-8 encoded byte sequences."""
    return hmac.compare_digest(
        provided.encode("utf-8"),
        expected.encode("utf-8"),
    )


def _is_valid_secret_value(raw_value: Optional[str]) -> Tuple[bool, str]:
    """Validates a configured secret without ever returning its value."""
    if raw_value is None:
        return False, "missing"
    cleaned = raw_value.strip()
    if not cleaned:
        return False, "empty"
    if len(cleaned) < MIN_KEY_LENGTH:
        return False, f"shorter_than_{MIN_KEY_LENGTH}_chars"
    lowered = cleaned.lower()
    if lowered in REJECTED_EXACT_LOWER:
        return False, "rejected_placeholder"
    for prefix in REJECTED_PREFIXES:
        if lowered.startswith(prefix):
            return False, "rejected_legacy_or_placeholder_prefix"
    return True, "ok"


def get_allowed_origins() -> Set[str]:
    """Reads explicit CORS / WebSocket Origin allowlist from environment."""
    origins: Set[str] = set(DEFAULT_ALLOWED_ORIGINS)
    raw_extra = os.getenv(ENV_ALLOWED_ORIGINS, "")
    for item in raw_extra.split(","):
        cleaned = item.strip().rstrip("/")
        if cleaned and cleaned != "*":
            origins.add(cleaned)
    return origins


def validate_auth_configuration() -> None:
    """
    Fail-closed startup check invoked during application lifespan / server boot.
    Raises RuntimeError with variable names (never values) if any key is weak, missing, or duplicated.
    """
    required_vars = (
        ENV_VIEWER_KEY,
        ENV_OPERATOR_KEY,
        ENV_ADMIN_KEY,
        ENV_EDGE_TOKEN,
    )
    problems: List[str] = []
    seen_values: Dict[str, str] = {}

    for var_name in required_vars:
        val = os.getenv(var_name)
        ok, reason = _is_valid_secret_value(val)
        if not ok:
            problems.append(f"{var_name} ({reason})")
            continue
        cleaned = val.strip()  # type: ignore[union-attr]
        if cleaned in seen_values:
            problems.append(f"{var_name} (duplicates_{seen_values[cleaned]})")
        else:
            seen_values[cleaned] = var_name

    try:
        get_runtime_tenant_id()
    except RuntimeError:
        problems.append(f"{ENV_TENANT_ID} (invalid_identifier)")

    principal_ids: Set[str] = set()
    for actor, env_name in ENV_PRINCIPAL_IDS.items():
        principal_id = os.getenv(env_name, actor).strip()
        if not _IDENTITY_PATTERN.fullmatch(principal_id):
            problems.append(f"{env_name} (invalid_identifier)")
        elif principal_id in principal_ids:
            problems.append(f"{env_name} (duplicate_principal_id)")
        else:
            principal_ids.add(principal_id)

    if problems:
        summary = ", ".join(problems)
        logger.critical(f"Startup authentication configuration validation failed: {summary}")
        raise RuntimeError(
            f"AZARK OS fail-closed startup aborted: invalid security credentials for [{summary}]. "
            f"Configure distinct secrets of at least {MIN_KEY_LENGTH} characters."
        )


def extract_http_credential(
    x_azark_api_key: Optional[str],
    authorization: Optional[str],
) -> Tuple[Optional[str], str]:
    """
    Extracts API credential from X-AZARK-API-KEY or 'Authorization: Bearer <token>'.
    Returns (credential_or_none, source_label).
    """
    if x_azark_api_key is not None:
        cleaned = x_azark_api_key.strip()
        if cleaned:
            return cleaned, "X-AZARK-API-KEY"
    if authorization is not None:
        auth_clean = authorization.strip()
        parts = auth_clean.split(None, 1)
        if len(parts) == 2 and parts[0].lower() == "bearer":
            bearer_token = parts[1].strip()
            if bearer_token:
                return bearer_token, "Authorization:Bearer"
    return None, "none"


def authenticate_http_token(
    token: Optional[str],
    *,
    source_label: str = "header",
    request_path: str = "<unknown>",
) -> AuthPrincipal:
    """
    Validates an extracted HTTP credential against current environment role keys.
    Rejects missing, weak, legacy, Edge-only, or mismatched credentials with 401.
    """
    if not token:
        logger.warning(f"HTTP auth rejected (missing credential) on path={request_path}")
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Missing required authentication credential (X-AZARK-API-KEY or Authorization: Bearer).",
            headers={"WWW-Authenticate": "Bearer"},
        )

    token_ok, _ = _is_valid_secret_value(token)
    if not token_ok:
        logger.warning(
            f"HTTP auth rejected (malformed/legacy/placeholder credential) source={source_label} path={request_path}"
        )
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid authentication credential.",
            headers={"WWW-Authenticate": "Bearer"},
        )

    # Explicitly reject Edge telemetry token on HTTP routes
    edge_raw = os.getenv(ENV_EDGE_TOKEN)
    edge_ok, _ = _is_valid_secret_value(edge_raw)
    if edge_ok and _constant_time_equals(token, edge_raw.strip()):  # type: ignore[union-attr]
        logger.warning(
            f"HTTP auth rejected (edge telemetry token forbidden on HTTP) source={source_label} path={request_path}"
        )
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Edge telemetry token is not valid for HTTP endpoints.",
            headers={"WWW-Authenticate": "Bearer"},
        )

    role_bindings: Tuple[Tuple[str, Role, str, str], ...] = (
        (ENV_ADMIN_KEY, Role.ADMIN, "admin", ENV_PRINCIPAL_IDS["admin"]),
        (ENV_OPERATOR_KEY, Role.OPERATOR, "operator", ENV_PRINCIPAL_IDS["operator"]),
        (ENV_VIEWER_KEY, Role.READ, "viewer", ENV_PRINCIPAL_IDS["viewer"]),
    )

    matched_principal: Optional[AuthPrincipal] = None
    for env_name, role, actor_name, principal_env in role_bindings:
        expected_raw = os.getenv(env_name)
        valid_cfg, _ = _is_valid_secret_value(expected_raw)
        if not valid_cfg:
            continue
        if _constant_time_equals(token, expected_raw.strip()):  # type: ignore[union-attr]
            if matched_principal is None:
                principal_id = os.getenv(principal_env, actor_name).strip()
                matched_principal = AuthPrincipal(
                    role=role,
                    actor=principal_id,
                    credential_source=source_label,
                    principal_id=principal_id,
                    tenant_id=get_runtime_tenant_id(),
                )

    if matched_principal is None:
        logger.warning(
            f"HTTP auth rejected (unrecognized credential) source={source_label} path={request_path}"
        )
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid authentication credential.",
            headers={"WWW-Authenticate": "Bearer"},
        )

    return matched_principal


def require_role(min_role: Role):
    """FastAPI dependency factory enforcing minimum RBAC role."""

    async def _dependency(
        request: Request,
        x_azark_api_key: Optional[str] = Header(None, alias="X-AZARK-API-KEY"),
        authorization: Optional[str] = Header(None),
    ) -> AuthPrincipal:
        path = request.url.path if request and request.url else "<unknown>"
        token, source_label = extract_http_credential(x_azark_api_key, authorization)
        principal = authenticate_http_token(
            token,
            source_label=source_label,
            request_path=path,
        )
        if principal.role < min_role:
            logger.warning(
                f"HTTP authorization forbidden actor={principal.actor} role={principal.role.name} "
                f"required={min_role.name} path={path}"
            )
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=f"Insufficient permissions: requires {min_role.name} role.",
            )
        return principal

    return _dependency


async def authenticate_websocket(websocket: WebSocket, trace_id: str = "") -> str:
    """
    Verifies WebSocket Origin allowlist (when Origin header is present) and EDGE_AUTH_TOKEN
    via constant-time UTF-8 comparison BEFORE websocket.accept().
    Closes with WS_1008_POLICY_VIOLATION and raises WebSocketDisconnect on failure.
    """
    client_host = websocket.client.host if websocket.client else "unknown"
    origin = websocket.headers.get("origin")
    if origin is not None:
        normalized_origin = origin.strip().rstrip("/")
        if normalized_origin not in get_allowed_origins():
            logger.warning(
                f"WebSocket rejected (disallowed Origin={normalized_origin!r}) client={client_host} trace={trace_id}"
            )
            await websocket.close(code=status.WS_1008_POLICY_VIOLATION)
            raise WebSocketDisconnect(code=status.WS_1008_POLICY_VIOLATION)

    provided_token = (websocket.query_params.get("token") or "").strip()
    expected_raw = os.getenv(ENV_EDGE_TOKEN)
    expected_ok, _ = _is_valid_secret_value(expected_raw)
    provided_ok, _ = _is_valid_secret_value(provided_token)

    if (
        not expected_ok
        or not provided_ok
        or not _constant_time_equals(provided_token, expected_raw.strip())  # type: ignore[union-attr]
    ):
        logger.warning(
            f"WebSocket rejected (missing or invalid edge token) client={client_host} trace={trace_id}"
        )
        await websocket.close(code=status.WS_1008_POLICY_VIOLATION)
        raise WebSocketDisconnect(code=status.WS_1008_POLICY_VIOLATION)

    return "edge-telemetry"
