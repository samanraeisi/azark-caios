from uuid import uuid4
from datetime import datetime, timezone
import os
from typing import Optional, Dict, Any
from fastapi import APIRouter, Depends, HTTPException, Query, status
from core.security.api_auth import AuthPrincipal, Role, require_role
from pydantic import BaseModel

from core.security.egress.types import NetworkProfile
from core.security.egress.state import NetworkSecurityState
from core.security.egress.audit import NetworkAuditLedger, NetworkPolicyAuditEvent
from core.security.egress.presets import DomainPresets

router = APIRouter(prefix="/api/nexus/security/network", tags=["Sentinel Network Security"])

class OverridePayload(BaseModel):
    override_profile: Optional[str] = None
    clear_override: Optional[bool] = False

@router.get("/status")
@router.get("/status/")
async def get_network_status(
    profile: Optional[str] = Query(None, description="فیلتر بر اساس پروفایل شبکه"),
    task_id: Optional[str] = Query(None, description="فیلتر بر اساس تسک"),
    limit: int = Query(25, ge=1, le=100, description="حداکثر تعداد رکوردهای ممیزی"),
    _principal: AuthPrincipal = Depends(require_role(Role.READ)),
):
    recent_events = await NetworkAuditLedger.get_recent_events_async(
        limit=limit,
        profile=profile.strip().lower() if profile else None,
        task_id=task_id,
    )
    return {
        "current_default_profile": NetworkSecurityState.system_default_profile.value,
        "owner_override": NetworkSecurityState.active_owner_override.value if NetworkSecurityState.active_owner_override else None,
        "available_profiles": [p.value for p in NetworkProfile],
        "presets_catalog": list(DomainPresets.CATALOG.keys()),
        "operational_balance_mode": True,
        "recent_audit_events": recent_events,
    }

@router.post("/override")
@router.post("/override/")
async def set_owner_override(
    body: OverridePayload,
    _principal: AuthPrincipal = Depends(require_role(Role.ADMIN)),
):
    if body.clear_override:
        NetworkSecurityState.clear_override()
        action_desc = "Owner override cleared (returned to system default)"
    elif body.override_profile:
        cleaned_profile = body.override_profile.strip().lower()
        try:
            matched_profile = NetworkProfile(cleaned_profile)
            NetworkSecurityState.set_override(matched_profile)
            action_desc = f"Owner override set to '{matched_profile.value}'"
        except ValueError:
            valid_profiles = [p.value for p in NetworkProfile]
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Invalid network profile: '{body.override_profile}'. Valid options: {valid_profiles}"
            )
    else:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="No valid override instruction provided."
        )

    # ثبت رویداد ممیزی شبکه در دفتر کل (Ledger)
    effective_profile = NetworkSecurityState.get_effective_profile()
    audit_event = NetworkPolicyAuditEvent(
        session_id="owner-session",
        task_id="owner-override-control",
        requested_profile=NetworkSecurityState.system_default_profile,
        authorized_profile=effective_profile,
        effective_network_mode="none" if effective_profile == NetworkProfile.ISOLATED else "bridge",
        decision_source="owner_override",
        reason=action_desc,
        is_unrestricted=(effective_profile == NetworkProfile.OPEN_BRIDGE),
        masked_env_keys=["AUTH_HEADER"],
    )
    NetworkAuditLedger.record(audit_event)

    # SENTINEL-TELEMETRY-STREAM: Broadcast owner override update
    try:
        from core.communication.ws_manager import ws_manager
        override_envelope = {
            "eventId": str(uuid4()),
            "eventType": "security.sentinel.override_updated",
            "schemaVersion": "1.0",
            "occurredAt": datetime.now(timezone.utc).isoformat(),
            "source": "sentinel.network_security",
            "payload": {
                "current_default_profile": NetworkSecurityState.system_default_profile.value,
                "owner_override": NetworkSecurityState.active_owner_override.value if NetworkSecurityState.active_owner_override else None,
            },
        }
        ws_manager.broadcast_sync(override_envelope)
    except Exception:
        pass

    return {
        "status": "success",
        "active_owner_override": NetworkSecurityState.active_owner_override.value if NetworkSecurityState.active_owner_override else None,
        "audit_event_id": str(audit_event.event_id),
    }
