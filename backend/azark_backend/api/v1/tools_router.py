"""
Enterprise API endpoints exposing registered tool contracts and immutable
operator tool execution audit logs for the AZARK OS Dashboard (AZK-R7).
"""

from __future__ import annotations

import os
from typing import Any, Dict, Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from core.security.api_auth import AuthPrincipal, Role, require_role

from core.security.tool_audit import OperatorToolAuditLedger, ToolAuditOutcome
from core.tools.schemas import RiskLevel

router = APIRouter(tags=["Tools & Execution Audit"])


@router.get("/api/v1/tools/contracts")
@router.get("/api/nexus/tools/contracts")
async def list_tool_contracts(
    request: Request,
    risk_level: Optional[str] = Query(None, description="Filter by RiskLevel (LOW, MEDIUM, HIGH, CRITICAL)"),
    requires_approval: Optional[bool] = Query(None, description="Filter by human approval requirement"),
    _principal: AuthPrincipal = Depends(require_role(Role.READ)),
) -> Dict[str, Any]:
    """Returns canonical ToolContracts for all tools registered in the active NexusGateway."""

    nexus = getattr(request.app.state, "nexus", None)
    if nexus is None or getattr(nexus, "tool_registry", None) is None:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Canonical Nexus ToolRegistry is not initialized.",
        )

    contracts = nexus.tool_registry.get_all_contracts()
    serialized = []
    for contract in contracts:
        if risk_level and contract.risk_level.value != risk_level.strip().upper():
            continue
        if requires_approval is not None and contract.requires_human_approval != requires_approval:
            continue
        serialized.append(contract.model_dump(mode="json"))

    serialized.sort(key=lambda item: item["name"])
    return {
        "total": len(serialized),
        "contracts": serialized,
    }


@router.get("/api/v1/security/tool-audit")
@router.get("/api/nexus/security/tool-audit")
async def get_tool_execution_audit(
    limit: int = Query(50, ge=1, le=200, description="Maximum number of audit events to return"),
    offset: int = Query(0, ge=0, description="Pagination offset"),
    task_id: Optional[str] = Query(None, description="Filter by task_id"),
    tool_name: Optional[str] = Query(None, description="Filter by programmatic tool name"),
    outcome: Optional[str] = Query(None, description="Filter by outcome (ALLOWED, BLOCKED_POLICY, BLOCKED_INJECTION, FAILED_EXECUTION)"),
    risk_level: Optional[str] = Query(None, description="Filter by risk_level (LOW, MEDIUM, HIGH, CRITICAL)"),
    _principal: AuthPrincipal = Depends(require_role(Role.READ)),
) -> Dict[str, Any]:
    """Queries the append-only OperatorToolAuditLedger (PostgreSQL with in-memory fallback)."""

    normalized_outcome: Optional[str] = None
    if outcome:
        cleaned_outcome = outcome.strip().upper()
        valid_outcomes = {item.value for item in ToolAuditOutcome}
        if cleaned_outcome not in valid_outcomes:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Invalid outcome '{outcome}'. Valid options: {sorted(valid_outcomes)}",
            )
        normalized_outcome = cleaned_outcome

    normalized_risk: Optional[str] = None
    if risk_level:
        cleaned_risk = risk_level.strip().upper()
        valid_risks = {item.value for item in RiskLevel}
        if cleaned_risk not in valid_risks:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Invalid risk_level '{risk_level}'. Valid options: {sorted(valid_risks)}",
            )
        normalized_risk = cleaned_risk

    events = await OperatorToolAuditLedger.get_recent_events_async(
        limit=limit,
        offset=offset,
        task_id=task_id.strip() if task_id else None,
        tool_name=tool_name.strip() if tool_name else None,
        outcome=normalized_outcome,
        risk_level=normalized_risk,
    )

    persistent_connected = bool(
        OperatorToolAuditLedger._store
        and getattr(OperatorToolAuditLedger._store, "pool", None)
    )

    return {
        "storage_backend": "postgresql" if persistent_connected else "in_memory_ring_buffer",
        "count": len(events),
        "limit": limit,
        "offset": offset,
        "events": events,
    }
