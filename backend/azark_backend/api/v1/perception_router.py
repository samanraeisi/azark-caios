from __future__ import annotations

from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, status
from pydantic import BaseModel, Field

from core.perception.perception_guard import (
    ObservationDeniedError,
    ObservationRateLimitError,
    PerceptionGuard,
    PerceptionIntegrationError,
    ProviderUnavailableError,
    get_perception_guard,
)
from core.security.api_auth import AuthPrincipal, Role, require_role


router = APIRouter(prefix="/api/v1/perception", tags=["perception"])

READ_AUTH = require_role(Role.READ)
ADMIN_AUTH = require_role(Role.ADMIN)


class KillSwitchRequest(BaseModel):
    engage: bool
    reason: str = Field(..., max_length=1000)


class ObservationRequest(BaseModel):
    kind: Literal["window", "accessibility", "screen"]
    purpose: str = Field(..., max_length=1000)
    consent_granted: bool = False


@router.get("/status", summary="Read perception guard status")
async def get_perception_status(
    guard: PerceptionGuard = Depends(get_perception_guard),
    _principal: AuthPrincipal = Depends(READ_AUTH),
) -> dict[str, Any]:
    return guard.status_snapshot()


@router.post("/kill-switch", summary="Engage or release the perception kill switch")
async def set_perception_kill_switch(
    body: KillSwitchRequest,
    guard: PerceptionGuard = Depends(get_perception_guard),
    principal: AuthPrincipal = Depends(ADMIN_AUTH),
) -> dict[str, Any]:
    actor_id = principal.principal_id or principal.actor
    try:
        if body.engage:
            guard.engage_kill_switch(actor_id, body.reason)
        else:
            guard.release_kill_switch(actor_id, body.reason)
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(exc),
        ) from exc
    return {"status": guard.status_snapshot()}


@router.post("/observe", summary="Request a policy-checked perception observation")
async def observe(
    body: ObservationRequest,
    guard: PerceptionGuard = Depends(get_perception_guard),
    principal: AuthPrincipal = Depends(ADMIN_AUTH),
) -> dict[str, Any]:
    try:
        return guard.observe(
            kind=body.kind,
            actor_id=principal.principal_id or principal.actor,
            purpose=body.purpose,
            consent_granted=body.consent_granted,
        )
    except ObservationDeniedError as exc:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=str(exc),
        ) from exc
    except ObservationRateLimitError as exc:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail=str(exc),
        ) from exc
    except (ProviderUnavailableError, PerceptionIntegrationError) as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=str(exc),
        ) from exc


@router.get("/audit", summary="Read the perception audit chain")
async def get_perception_audit(
    limit: int = Query(default=50, ge=1, le=200),
    guard: PerceptionGuard = Depends(get_perception_guard),
    _principal: AuthPrincipal = Depends(READ_AUTH),
) -> dict[str, Any]:
    return {
        "chain_valid": guard.ledger.verify_chain(),
        "entries": [entry.to_dict() for entry in guard.ledger.recent(limit=limit)],
    }
