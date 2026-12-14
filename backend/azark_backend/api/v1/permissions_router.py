"""
AZARK OS — Authoritative Permissions & Approval Router (AG10-02-A).
Exposes Human-in-the-Loop decision gateway over FastAPI.
"""
import logging
from typing import Any, Dict, List, Optional
from uuid import UUID
from datetime import datetime, timezone
from fastapi import APIRouter, Depends, Request, HTTPException, Query, status
from core.security.api_auth import AuthPrincipal, Role, require_role
from pydantic import BaseModel, Field

from core.security.approval_tiers import RiskTier
from core.security.policy_gate import ApprovalStatus, StoredApprovalRequest

logger = logging.getLogger("AZARK.API.Permissions")
router = APIRouter(prefix="/api/v1/security/permissions", tags=["Sentinel Human-in-the-Loop Gate"])




class ApprovalDecisionPayload(BaseModel):
    """Client decision command. task_id or arguments are intentionally forbidden from client trust."""
    request_id: str = Field(..., description="Unique pending request identifier.")
    decision: str = Field(..., description="'approve' or 'reject'")
    reason: Optional[str] = Field(None, description="Optional audit reason recorded by operator.")
    step_up: Optional[Dict[str, Any]] = Field(None, description="Optional cryptographic step-up proof.")


class PendingRequestDTO(BaseModel):
    request_id: str
    task_id: str
    session_id: str
    tool_name: str
    tool_title: Optional[str] = None
    tool_kind: Optional[str] = None
    tool_arguments: Dict[str, Any] = Field(default_factory=dict)
    action_fingerprint: str
    risk_tier: int = 2
    requires_step_up: bool = False
    step_up_methods: List[str] = Field(default_factory=list)
    status: str
    requested_at: str
    expires_at: str
    risk_level: str = "CRITICAL"


@router.get("/pending")
async def get_pending_approvals(
    request: Request,
    limit: int = Query(25, ge=1, le=100),
    _principal: AuthPrincipal = Depends(require_role(Role.OPERATOR)),
) -> Dict[str, Any]:
    """Retrieves all active unexpired approval requests from the authoritative store."""
    nexus = getattr(request.app.state, "nexus", None)
    if not nexus or not hasattr(nexus, "approval_store"):
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Security Runtime Gate is not available."
        )

    pending_list = await nexus.approval_store.get_all_pending()

    results: List[PendingRequestDTO] = []
    for item in pending_list[:limit]:
        _, risk_tier, _, action_fingerprint = nexus.policy_gate.get_action_risk(item)
        results.append(PendingRequestDTO(
            request_id=item.request_id,
            task_id=item.task_id,
            session_id=item.session_id,
            tool_name=item.tool_name,
            tool_title=item.tool_title,
            tool_kind=item.tool_kind,
            tool_arguments=item.tool_arguments,
            action_fingerprint=action_fingerprint,
            risk_tier=int(risk_tier),
            requires_step_up=risk_tier == RiskTier.HIGH_IMPACT,
            step_up_methods=["webauthn", "totp_typed"] if risk_tier == RiskTier.HIGH_IMPACT else [],
            status=item.status.value,
            requested_at=item.requested_at.isoformat(),
            expires_at=item.expires_at.isoformat(),
            risk_level="CRITICAL" if item.tool_name in ("terminal_exec", "write_file", "bash") else "HIGH"
        ))

    return {
        "status": "success",
        "count": len(results),
        "pending_requests": [r.model_dump() for r in results]
    }


@router.get("/{request_id}")
async def get_approval_detail(
    request_id: str,
    request: Request,
    _principal: AuthPrincipal = Depends(require_role(Role.OPERATOR)),
) -> Dict[str, Any]:
    """Retrieves authoritative details for a specific approval request."""
    nexus = getattr(request.app.state, "nexus", None)
    if not nexus or not hasattr(nexus, "approval_store"):
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Security Runtime Gate is not available."
        )

    req = await nexus.approval_store.get_request(str(request_id))
    if not req:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Approval request '{request_id}' not found."
        )
    _, risk_tier, _, action_fingerprint = nexus.policy_gate.get_action_risk(req)

    return {
        "status": "success",
        "request": {
            "request_id": req.request_id,
            "task_id": req.task_id,
            "session_id": req.session_id,
            "tool_name": req.tool_name,
            "tool_arguments": req.tool_arguments,
            "action_fingerprint": action_fingerprint,
            "risk_tier": int(risk_tier),
            "requires_step_up": risk_tier == RiskTier.HIGH_IMPACT,
            "step_up_methods": ["webauthn", "totp_typed"] if risk_tier == RiskTier.HIGH_IMPACT else [],
            "status": req.status.value,
            "requested_at": req.requested_at.isoformat(),
            "expires_at": req.expires_at.isoformat(),
            "decided_at": req.decided_at.isoformat() if req.decided_at else None,
            "decided_by": req.decided_by,
            "decision_reason": req.decision_reason
        }
    }


@router.post("/{request_id}/challenge")
async def create_step_up_challenge(
    request_id: str,
    request: Request,
    _principal: AuthPrincipal = Depends(require_role(Role.OPERATOR)),
) -> Dict[str, Any]:
    """Creates a single-use, action-bound challenge for a high-impact approval."""
    nexus = getattr(request.app.state, "nexus", None)
    if not nexus or not hasattr(nexus, "approval_store") or not hasattr(nexus, "policy_gate"):
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Security Policy Gate is not available."
        )

    req = await nexus.approval_store.get_request(str(request_id))
    if req is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Approval request '{request_id}' not found."
        )

    _, risk_tier, _, fingerprint = nexus.policy_gate.get_action_risk(req)
    if risk_tier == RiskTier.PERMANENTLY_DENIED:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="This action is permanently denied."
        )
    if risk_tier != RiskTier.HIGH_IMPACT:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Step-up challenges are available only for high-impact actions."
        )
    if req.status != ApprovalStatus.PENDING:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Request '{request_id}' is not pending."
        )
    if req.is_expired():
        raise HTTPException(
            status_code=status.HTTP_410_GONE,
            detail=f"Approval request '{request_id}' has expired."
        )

    challenge = nexus.policy_gate.create_step_up_challenge(req)
    if challenge is None:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="A step-up challenge could not be created for this action."
        )
    short_fingerprint = fingerprint[:8].upper()
    return {
        "challenge_id": challenge.challenge_id,
        "challenge": challenge.challenge,
        "action_fingerprint": fingerprint,
        "short_fingerprint": short_fingerprint,
        "expires_in_seconds": 60,
        "allowed_methods": ["webauthn", "totp_typed"],
        "typed_prompt": f"CONFIRM {short_fingerprint}",
    }


@router.post("/decision")
async def submit_approval_decision(
    body: ApprovalDecisionPayload,
    request: Request,
    principal: AuthPrincipal = Depends(require_role(Role.OPERATOR)),
) -> Dict[str, Any]:
    """
    Authoritative Human-in-the-Loop decision endpoint.
    Verifies credentials - checks state invariants - and issues execution grant atomically.
    """
    operator_identity = principal.actor

    nexus = getattr(request.app.state, "nexus", None)
    if not nexus or not hasattr(nexus, "policy_gate"):
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Security Policy Gate is not available."
        )

    req_id = str(body.request_id).strip()
    decision = body.decision.strip().lower()

    if decision not in ("approve", "reject", "deny"):
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=f"Invalid decision '{body.decision}'. Allowed decisions: approve - reject."
        )

    # Verify request existence and unexpired state
    existing_req = await nexus.approval_store.get_request(req_id)
    if not existing_req:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Approval request '{req_id}' not found."
        )

    _, risk_tier, _, _ = nexus.policy_gate.get_action_risk(existing_req)
    if risk_tier == RiskTier.PERMANENTLY_DENIED:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="This action is permanently denied."
        )

    if existing_req.status != ApprovalStatus.PENDING:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Request '{req_id}' is already decided (Status: {existing_req.status.value})."
        )

    if existing_req.is_expired():
        await nexus.approval_store.transition_state(req_id, ApprovalStatus.EXPIRED)
        raise HTTPException(
            status_code=status.HTTP_410_GONE,
            detail=f"Approval request '{req_id}' has expired."
        )

    if decision == "approve" and risk_tier == RiskTier.HIGH_IMPACT:
        if not nexus.policy_gate.verify_step_up(existing_req, body.step_up):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="A valid, unused step-up proof bound to this action is required."
            )

    # Execute authoritative decision in PolicyGate (task_id derived from stored state)
    if getattr(nexus, "permission_bridge", None) is not None:
        grant = await nexus.permission_bridge.resolve_pending_request(
            request_id=req_id,
            action=decision,
            decided_by=operator_identity,
            reason=body.reason,
        )
    else:
        grant = await nexus.policy_gate.process_dashboard_decision(
            request_id=req_id,
            action=decision,
            decided_by=operator_identity,
            reason=body.reason,
        )

    if decision == "approve":
        if not grant:
            raise HTTPException(
                status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                detail="Policy Gate failed to issue cryptographic grant for approved request."
            )
        return {
            "status": "APPROVED",
            "request_id": req_id,
            "grant_id": str(grant.grant_id),
            "tool_name": grant.tool_name,
            "message": "Authorization grant issued and registered for execution."
        }
    else:
        return {
            "status": "REJECTED",
            "request_id": req_id,
            "grant_id": None,
            "message": "Action rejected by operator. Execution halted safely."
        }
