"""
AZARK OS — Native Hardware Telemetry & Role-Bounded Control Plane (/api/v1/hardware).
Exposes the Rust `azark-hwctl` engine and PolicyGate capability matrix under RBAC.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Dict, Optional
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, HTTPException, Request, status
from pydantic import BaseModel, Field

from core.hardware.hwctl_bridge import get_hwctl_client
from core.security.api_auth import AuthPrincipal, Role, require_role
from core.security.execution_context import TrustedExecutionContext, TrustedExecutionRegistry
from core.security.policy_gate import ExecutionProfile, PendingApprovalStore, PolicyGate
from core.tools.hardware_tools import HardwareControlTool, normalize_hardware_action

router = APIRouter(prefix="/api/v1/hardware", tags=["Hardware Control"])

READ_AUTH = require_role(Role.READ)
OPERATOR_AUTH = require_role(Role.OPERATOR)

_hw_control_tool = HardwareControlTool()


class HardwareApplyRequest(BaseModel):
    action: str = Field(..., min_length=2, max_length=64)
    value: str = Field(default="", max_length=64)
    pid: Optional[int] = None
    allow_sudo: bool = Field(default=False)
    approval_grant_id: Optional[UUID] = None


@router.get("/snapshot")
async def get_hardware_snapshot(
    _principal: AuthPrincipal = Depends(READ_AUTH),
) -> Dict[str, Any]:
    snap = get_hwctl_client().snapshot()
    if not snap:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Native Rust hardware telemetry engine (azark-hwctl) unavailable.",
        )
    return {"status": "ok", "hardware": snap}


@router.get("/capabilities")
async def get_hardware_capabilities(
    principal: AuthPrincipal = Depends(READ_AUTH),
) -> Dict[str, Any]:
    gate = PolicyGate(registry=TrustedExecutionRegistry(), store=PendingApprovalStore())
    caller_profile = (
        ExecutionProfile.INTERACTIVE_ADMIN.value
        if principal.role >= Role.ADMIN
        else (
            ExecutionProfile.OPERATOR_REALTIME.value
            if principal.role >= Role.OPERATOR
            else "READ_ONLY"
        )
    )
    return {
        "status": "ok",
        "caller_role": principal.role.name,
        "caller_profile": caller_profile,
        "matrix": gate.get_capability_matrix(),
    }


@router.post("/apply")
async def apply_hardware_control(
    req: HardwareApplyRequest,
    request: Request,
    principal: AuthPrincipal = Depends(OPERATOR_AUTH),
) -> Dict[str, Any]:
    profile = (
        ExecutionProfile.INTERACTIVE_ADMIN
        if principal.role >= Role.ADMIN
        else ExecutionProfile.OPERATOR_REALTIME
    )
    norm_action = normalize_hardware_action(req.action)
    allowed = PolicyGate._HARDWARE_ACTIONS_BY_PROFILE[profile]
    if norm_action not in allowed:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=(
                f"Action '{norm_action}' is outside {profile.value} ceiling "
                f"(allowed: {sorted(allowed)}). ADMIN role required for full ceiling."
            ),
        )

    if req.allow_sudo and principal.role < Role.ADMIN:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Privileged hardware execution (allow_sudo=True) requires ADMIN role.",
        )

    nexus = getattr(request.app.state, "nexus", None)
    gate = getattr(request.app.state, "policy_gate", None)
    if gate is None:
        gate = getattr(nexus, "policy_gate", None) if nexus is not None else None
    if gate is None:
        gate = PolicyGate(registry=TrustedExecutionRegistry(), store=PendingApprovalStore())

    task_id = f"hardware-apply:{principal.actor}:{principal.role.name}"
    hw_args = {
        "action": norm_action,
        "value": req.value,
        "pid": req.pid,
        "allow_sudo": req.allow_sudo,
        "profile": profile.value,
    }
    policy_ctx = gate.evaluate_role_capability_trust(
        profile=profile,
        tool_name="hardware_control",
        arguments=hw_args,
        workspace_root=str(Path.cwd()),
        task_id=task_id,
        action_id=f"hw-{uuid4().hex[:12]}",
    )
    if policy_ctx is None:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=f"PolicyGate[{profile.value}] denied hardware_control action '{norm_action}'.",
        )

    if norm_action == "snapshot":
        trust_ctx = policy_ctx
    else:
        gate.registry.revoke_grant(policy_ctx.approval_grant_id, "Temporary hardware policy preflight grant")
        grant_id = req.approval_grant_id
        grant = (
            gate.registry.get_grant(grant_id)
            if grant_id is not None and isinstance(gate.registry, TrustedExecutionRegistry)
            else None
        )
        expected_target = f"hardware:{norm_action}"
        if (
            grant is None
            or grant.tool_name != "hardware_control"
            or grant.task_id != task_id
            or grant.target_path != expected_target
        ):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="A valid single-use grant bound to this hardware action is required.",
            )
        trust_ctx = TrustedExecutionContext(
            task_id=grant.task_id,
            action_id=grant.action_id,
            tool_name=grant.tool_name,
            action_fingerprint=grant.action_fingerprint,
            target_path=grant.target_path,
            approval_grant_id=grant.grant_id,
            registry=gate.registry,
        )

    result = _hw_control_tool.execute(
        execution_context=trust_ctx,
        action=norm_action,
        value=req.value,
        profile=profile.value,
        pid=req.pid,
        allow_sudo=req.allow_sudo,
    )
    if not result.success:
        code = (
            status.HTTP_403_FORBIDDEN
            if result.evidence == "POLICY_GATE_BLOCKED"
            or (
                isinstance(result.data, dict)
                and (result.data.get("result") or {}).get("permission_denied")
            )
            else status.HTTP_400_BAD_REQUEST
        )
        raise HTTPException(
            status_code=code,
            detail=result.error_message or "Hardware control failed.",
        )

    return {
        "status": "ok",
        "actor": principal.actor,
        "profile": profile.value,
        "grant_id": str(trust_ctx.approval_grant_id),
        "evidence": result.evidence,
        "data": result.data,
    }
