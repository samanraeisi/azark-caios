"""
Backward-compatible security shim delegating all authentication to core.security.api_auth.
Contains zero hardcoded credentials.
"""

from __future__ import annotations

from typing import Dict, List

from fastapi import Depends, Header, WebSocket

from core.security.api_auth import (
    Role,
    authenticate_http_token,
    authenticate_websocket,
    extract_http_credential,
    require_role,
)
from core.security.permissions import SecurityScope


def _scopes_to_min_role(required_scopes: List[SecurityScope]) -> Role:
    if SecurityScope.SYSTEM_ADMIN in required_scopes:
        return Role.ADMIN
    if (
        SecurityScope.AGENT_EXECUTE in required_scopes
        or SecurityScope.MEMORY_WRITE in required_scopes
    ):
        return Role.OPERATOR
    return Role.READ


def _role_to_scopes(role: Role) -> List[SecurityScope]:
    if role >= Role.ADMIN:
        return [
            SecurityScope.SYSTEM_ADMIN,
            SecurityScope.AGENT_EXECUTE,
            SecurityScope.MEMORY_READ,
            SecurityScope.MEMORY_WRITE,
            SecurityScope.EVENT_STREAM,
        ]
    if role >= Role.OPERATOR:
        return [
            SecurityScope.AGENT_EXECUTE,
            SecurityScope.MEMORY_READ,
            SecurityScope.MEMORY_WRITE,
            SecurityScope.EVENT_STREAM,
        ]
    return [
        SecurityScope.MEMORY_READ,
        SecurityScope.EVENT_STREAM,
    ]


async def get_current_user(
    x_azark_api_key: str | None = Header(None, alias="X-AZARK-API-KEY"),
    authorization: str | None = Header(None),
) -> Dict:
    token, source = extract_http_credential(x_azark_api_key, authorization)
    principal = authenticate_http_token(token, source_label=source)
    return {
        "user": principal.actor,
        "role": principal.role.name,
        "scopes": _role_to_scopes(principal.role),
    }


async def get_ws_current_user(websocket: WebSocket) -> Dict:
    actor = await authenticate_websocket(websocket)
    return {
        "user": actor,
        "role": Role.READ.name,
        "scopes": [SecurityScope.EVENT_STREAM],
    }


def require_scopes(required_scopes: List[SecurityScope]):
    min_role = _scopes_to_min_role(required_scopes)

    def scope_checker(principal=Depends(require_role(min_role))) -> Dict:
        return {
            "user": principal.actor,
            "role": principal.role.name,
            "scopes": _role_to_scopes(principal.role),
        }

    return scope_checker
