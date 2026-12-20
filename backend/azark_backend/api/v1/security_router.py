from uuid import uuid4
from datetime import datetime, timezone
import os
from typing import Optional, Dict, Any, List
from fastapi import APIRouter, Depends, HTTPException, Query, status
from core.security.api_auth import AuthPrincipal, Role, require_role
from pydantic import BaseModel, Field

from core.security.egress.types import NetworkProfile
from core.security.egress.state import NetworkSecurityState
from core.security.egress.audit import NetworkAuditLedger, NetworkPolicyAuditEvent
from core.security.egress.presets import DomainPresets
from core.security.ifc import (
    Confidentiality,
    FlowLabel,
    Integrity,
    SinkDescriptor,
    compute_payload_sha256,
    get_ifc_runtime_guard,
)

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


# ---------------------------------------------------------------------------
# Phase 4 Information Flow Control (IFC) & Data Lineage Governance Endpoints
# ---------------------------------------------------------------------------


class IFCSinkPayload(BaseModel):
    sink_id: str = Field(..., min_length=1)
    max_confidentiality: str
    min_integrity: str
    allowed_compartments: List[str] = Field(default_factory=list)
    egress_mode: str = "LOCAL_ONLY"
    description: str = ""


class IFCEvaluatePayload(BaseModel):
    sink_id: Optional[str] = None
    sink: Optional[IFCSinkPayload] = None
    node_id: Optional[str] = None
    confidentiality: Optional[str] = None
    integrity: Optional[str] = None
    compartments: List[str] = Field(default_factory=list)
    source_id: str = "api_evaluate"
    operation: str = "api_evaluate"
    payload: Optional[str] = None
    payload_sha256: Optional[str] = None
    parent_node_ids: Optional[List[str]] = None
    declassification_token_id: Optional[str] = None


class IFCDeclassifyPayload(BaseModel):
    node_id: str = Field(..., min_length=1)
    sink_id: str = Field(..., min_length=1)
    payload_sha256: str = Field(..., min_length=1)
    reason: str = Field(..., min_length=1)
    ttl_seconds: float = Field(default=300.0, gt=0, le=3600.0)
    target_confidentiality: Optional[str] = None
    target_integrity: Optional[str] = None
    target_compartments: Optional[List[str]] = None


def _parse_confidentiality(raw: str, field_name: str = "confidentiality") -> Confidentiality:
    key = raw.strip().upper()
    try:
        return Confidentiality[key]
    except KeyError as exc:
        valid = [c.name for c in Confidentiality]
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Invalid {field_name}: '{raw}'. Valid options: {valid}",
        ) from exc


def _parse_integrity(raw: str, field_name: str = "integrity") -> Integrity:
    key = raw.strip().upper()
    try:
        return Integrity[key]
    except KeyError as exc:
        valid = [i.name for i in Integrity]
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Invalid {field_name}: '{raw}'. Valid options: {valid}",
        ) from exc


@router.get("/ifc/status")
async def get_ifc_status(
    _principal: AuthPrincipal = Depends(require_role(Role.READ)),
) -> Dict[str, Any]:
    return get_ifc_runtime_guard().status_snapshot()


@router.post("/ifc/evaluate")
async def evaluate_ifc_flow(
    body: IFCEvaluatePayload,
    _principal: AuthPrincipal = Depends(require_role(Role.OPERATOR)),
) -> Dict[str, Any]:
    if body.sink_id and body.sink is not None:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Provide either 'sink_id' or 'sink', not both.",
        )
    if not body.sink_id and body.sink is None:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Either 'sink_id' or 'sink' is required.",
        )

    target_sink: Any
    if body.sink is not None:
        try:
            target_sink = SinkDescriptor(
                sink_id=body.sink.sink_id.strip(),
                max_confidentiality=_parse_confidentiality(
                    body.sink.max_confidentiality, "max_confidentiality"
                ),
                min_integrity=_parse_integrity(body.sink.min_integrity, "min_integrity"),
                allowed_compartments=frozenset(body.sink.allowed_compartments),
                egress_mode=body.sink.egress_mode,
                description=body.sink.description,
            )
        except ValueError as exc:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=str(exc),
            ) from exc
    else:
        target_sink = body.sink_id.strip() if body.sink_id else ""

    guard = get_ifc_runtime_guard()
    digest = body.payload_sha256.strip() if body.payload_sha256 else ""
    has_label_fields = body.confidentiality is not None or body.integrity is not None
    source_node_id: Optional[str] = None

    if body.parent_node_ids:
        if body.node_id and guard.lineage.get_node(body.node_id.strip()) is not None:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=f"Lineage node '{body.node_id.strip()}' already exists.",
            )
        try:
            merged_env = guard.merge_data(
                body.parent_node_ids,
                merged_payload=body.payload,
                payload_sha256=digest or None,
                operation=body.operation,
                node_id=body.node_id.strip() if body.node_id else None,
                source_id=body.source_id,
            )
        except KeyError as exc:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=str(exc),
            ) from exc
        except (ValueError, TypeError) as exc:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=str(exc),
            ) from exc
        source_node_id = merged_env.lineage_node_id
        decision = guard.evaluate_sink(
            merged_env,
            target_sink,
            payload_sha256=digest,
            declassification_token=body.declassification_token_id,
        )
    elif body.node_id and not has_label_fields:
        source_node_id = body.node_id.strip()
        decision = guard.evaluate_sink(
            source_node_id,
            target_sink,
            payload_sha256=digest,
            declassification_token=body.declassification_token_id,
        )
    else:
        if body.confidentiality is None or body.integrity is None:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=(
                    "Provide either an existing 'node_id', 'parent_node_ids', or both "
                    "'confidentiality' and 'integrity'."
                ),
            )
        cleaned_node_id = body.node_id.strip() if body.node_id else None
        if cleaned_node_id and guard.lineage.get_node(cleaned_node_id) is not None:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=(
                    f"Lineage node '{cleaned_node_id}' already exists; omit label fields "
                    "to evaluate it or supply a new node_id."
                ),
            )
        try:
            label = FlowLabel(
                confidentiality=_parse_confidentiality(body.confidentiality),
                integrity=_parse_integrity(body.integrity),
                compartments=frozenset(body.compartments),
                source_id=body.source_id,
            )
            effective_digest = digest or compute_payload_sha256(
                body.payload if body.payload is not None else ""
            )
            env = guard.ingest_data(
                payload_sha256=effective_digest,
                label=label,
                operation=body.operation,
                node_id=cleaned_node_id,
            )
        except ValueError as exc:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=str(exc),
            ) from exc
        source_node_id = env.lineage_node_id
        decision = guard.evaluate_sink(
            env,
            target_sink,
            payload_sha256=effective_digest,
            declassification_token=body.declassification_token_id,
        )

    return {
        "allowed": decision.allowed,
        "action": decision.action,
        "reason": decision.reason,
        "sink_id": decision.sink_id,
        "lineage_node_id": decision.lineage_node_id,
        "source_node_id": source_node_id,
        "payload_sha256": decision.payload_sha256,
        "effective_label": (
            decision.effective_label.to_dict() if decision.effective_label is not None else None
        ),
        "violations": list(decision.violations),
        "declassification_token_id": decision.declassification_token_id,
        "ledger_entry": (
            decision.ledger_entry.to_dict() if decision.ledger_entry is not None else None
        ),
        "chain_valid": guard.lineage.verify_chain(),
    }


@router.get("/ifc/lineage/{node_id}")
async def get_ifc_lineage(
    node_id: str,
    _principal: AuthPrincipal = Depends(require_role(Role.READ)),
) -> Dict[str, Any]:
    trace = get_ifc_runtime_guard().trace_lineage(node_id)
    if not trace["found"]:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Lineage node '{node_id}' not found.",
        )
    return trace


@router.post("/ifc/declassify")
async def issue_ifc_declassification_token(
    body: IFCDeclassifyPayload,
    principal: AuthPrincipal = Depends(require_role(Role.ADMIN)),
) -> Dict[str, Any]:
    target_conf = (
        _parse_confidentiality(body.target_confidentiality, "target_confidentiality")
        if body.target_confidentiality is not None
        else None
    )
    target_integ = (
        _parse_integrity(body.target_integrity, "target_integrity")
        if body.target_integrity is not None
        else None
    )
    target_compartments = (
        frozenset(body.target_compartments)
        if body.target_compartments is not None
        else None
    )
    approver_id = principal.principal_id or principal.actor or "admin"
    try:
        token = get_ifc_runtime_guard().issue_declassification_token(
            lineage_node_id=body.node_id,
            sink_id=body.sink_id,
            payload_sha256=body.payload_sha256,
            reason=body.reason,
            approver_id=approver_id,
            ttl_seconds=body.ttl_seconds,
            target_confidentiality=target_conf,
            target_integrity=target_integ,
            target_compartments=target_compartments,
        )
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(exc),
        ) from exc

    return {
        "token_id": token.token_id,
        "node_id": token.lineage_node_id,
        "lineage_node_id": token.lineage_node_id,
        "sink_id": token.sink_id,
        "payload_sha256": token.payload_sha256,
        "reason": token.reason,
        "approver_id": token.approver_id,
        "target_confidentiality": (
            token.target_confidentiality.name if token.target_confidentiality is not None else None
        ),
        "target_integrity": (
            token.target_integrity.name if token.target_integrity is not None else None
        ),
        "target_compartments": (
            sorted(token.target_compartments) if token.target_compartments is not None else None
        ),
        "created_at": token.created_at.isoformat(),
        "expires_at": token.expires_at.isoformat() if token.expires_at is not None else None,
    }
