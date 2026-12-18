"""Read-only v2.0 defense-status endpoint (owner/READ auth, fail-closed)."""

from __future__ import annotations

from typing import Any, Dict

from fastapi import APIRouter, Depends

from core.runtime.v2_wiring import get_v2_defense_status
from core.security.api_auth import AuthPrincipal, Role, require_role

router = APIRouter(prefix="/api/v1/system", tags=["System"])


@router.get(
    "/v2-defense-status",
    dependencies=[Depends(require_role(Role.READ))],
)
async def get_v2_defense_status_endpoint(
    _principal: AuthPrincipal = Depends(require_role(Role.READ)),
) -> Dict[str, Any]:
    """Return the exact v2.0 defense-status contract (read-only)."""
    return get_v2_defense_status()
