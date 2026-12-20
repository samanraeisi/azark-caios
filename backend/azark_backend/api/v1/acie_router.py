"""Authenticated FastAPI router for ACIE skill crystallization and governed promotion.

All mutating endpoints require Role.ADMIN. Promotion and revocation strictly
enforce a single-use Ed25519 FounderGate grant bound to the exact canonical
action fingerprint and manifest SHA-256 hash. Boolean-only approval is always
rejected fail-closed with HTTP 403.
"""

from __future__ import annotations

from typing import Any, Literal, Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from pydantic import BaseModel, Field

from core.acie.skill_crystallizer import (
    CrystallizationError,
    EvidenceItem,
    GovernedSkillCatalog,
    get_acie_catalog,
)
from core.security.api_auth import AuthPrincipal, Role, require_role
from core.security.execution_context import TrustedExecutionRegistry
from core.security.founder_gate import FounderGate

router = APIRouter(prefix="/api/v1/acie", tags=["acie"])

READ_AUTH = require_role(Role.READ)
ADMIN_AUTH = require_role(Role.ADMIN)


class EvidenceItemPayload(BaseModel):
    evidence_id: str = Field(..., min_length=1, max_length=160)
    owner_id: str = Field(..., min_length=1, max_length=160)
    project_scope: str = Field(..., min_length=1, max_length=160)
    summary: str = Field(default="", max_length=2000)
    step_patterns: list[str] = Field(default_factory=list, max_length=32)
    quality_score: float = Field(..., ge=0.0, le=1.0)
    verification_passed: bool
    integrity: Literal["VERIFIED_LOCAL", "OWNER_SIGNED", "UNTRUSTED_EXTERNAL"]
    quarantined: bool = False


class CrystallizeProposalRequest(BaseModel):
    skill_name: str = Field(..., min_length=2, max_length=64)
    version: str = Field(..., min_length=5, max_length=32)
    evidence: list[EvidenceItemPayload] = Field(..., min_length=1, max_length=100)
    baseline_score: float = Field(default=0.5, ge=0.0, le=1.0)
    proposal_id: Optional[str] = Field(default=None, min_length=1, max_length=160)


class GovernedActionRequest(BaseModel):
    manifest_sha256: Optional[str] = Field(default=None, min_length=64, max_length=64)
    founder_artifact: Optional[dict[str, Any]] = None
    founder_approval: Optional[dict[str, Any]] = None
    owner_approved: bool = False
    reason: str = Field(default="", max_length=500)


def _get_founder_gate(request: Request) -> FounderGate:
    """Resolve FounderGate from app state or fail-closed env configuration."""
    gate = getattr(request.app.state, "founder_gate", None) if request is not None else None
    if isinstance(gate, FounderGate):
        return gate
    registry = (
        getattr(request.app.state, "founder_registry", None)
        if request is not None
        else None
    )
    if not isinstance(registry, TrustedExecutionRegistry):
        registry = TrustedExecutionRegistry()
        request.app.state.founder_registry = registry
    gate = FounderGate.from_env(registry)
    request.app.state.founder_gate = gate
    return gate


@router.get("/status", summary="Read ACIE skill catalog status")
async def get_acie_status(
    catalog: GovernedSkillCatalog = Depends(get_acie_catalog),
    _principal: AuthPrincipal = Depends(READ_AUTH),
) -> dict[str, Any]:
    return catalog.status_snapshot()


@router.get("/proposals", summary="List ACIE skill proposals")
async def list_acie_proposals(
    owner_id: Optional[str] = Query(default=None, max_length=160),
    project_scope: Optional[str] = Query(default=None, max_length=160),
    proposal_status: Optional[str] = Query(default=None, alias="status", max_length=32),
    catalog: GovernedSkillCatalog = Depends(get_acie_catalog),
    _principal: AuthPrincipal = Depends(READ_AUTH),
) -> dict[str, Any]:
    proposals = catalog.list_proposals(
        owner_id=owner_id,
        project_scope=project_scope,
        status=proposal_status,
    )
    return {
        "count": len(proposals),
        "proposals": [proposal.to_dict() for proposal in proposals],
    }


@router.post("/proposals/crystallize", summary="Synthesize and independently verify a skill proposal")
async def crystallize_acie_proposal(
    body: CrystallizeProposalRequest,
    catalog: GovernedSkillCatalog = Depends(get_acie_catalog),
    _principal: AuthPrincipal = Depends(ADMIN_AUTH),
) -> dict[str, Any]:
    evidence_items = [
        EvidenceItem(
            evidence_id=item.evidence_id,
            owner_id=item.owner_id,
            project_scope=item.project_scope,
            summary=item.summary,
            step_patterns=list(item.step_patterns),
            quality_score=item.quality_score,
            verification_passed=item.verification_passed,
            integrity=item.integrity,
            quarantined=item.quarantined,
        )
        for item in body.evidence
    ]
    try:
        proposal = catalog.crystallize_and_verify(
            skill_name=body.skill_name,
            version=body.version,
            evidence=evidence_items,
            baseline_score=body.baseline_score,
            proposal_id=body.proposal_id,
        )
    except CrystallizationError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=str(exc),
        ) from exc
    return proposal.to_dict()


@router.post(
    "/proposals/{proposal_id}/promote",
    summary="Promote a verified ACIE skill proposal with a signed FounderGate grant",
)
async def promote_acie_proposal(
    proposal_id: str,
    body: GovernedActionRequest,
    request: Request,
    catalog: GovernedSkillCatalog = Depends(get_acie_catalog),
    _principal: AuthPrincipal = Depends(ADMIN_AUTH),
) -> dict[str, Any]:
    artifact = body.founder_artifact or body.founder_approval
    if not artifact:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=(
                "FounderGate signed approval artifact required "
                "(owner_approved boolean alone is not sufficient)."
            ),
        )
    founder_gate = _get_founder_gate(request)
    try:
        proposal = catalog.promote(
            proposal_id,
            founder_gate=founder_gate,
            founder_artifact=artifact,
            expected_manifest_sha256=body.manifest_sha256,
            owner_approved=False,
        )
    except KeyError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=str(exc),
        ) from exc
    except PermissionError as exc:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=str(exc),
        ) from exc
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=str(exc),
        ) from exc
    return {"status": "ok", "founder_verified": True, "proposal": proposal.to_dict()}


@router.post(
    "/proposals/{proposal_id}/revoke",
    summary="Revoke a promoted ACIE skill proposal with a signed FounderGate grant",
)
async def revoke_acie_proposal(
    proposal_id: str,
    body: GovernedActionRequest,
    request: Request,
    catalog: GovernedSkillCatalog = Depends(get_acie_catalog),
    _principal: AuthPrincipal = Depends(ADMIN_AUTH),
) -> dict[str, Any]:
    artifact = body.founder_artifact or body.founder_approval
    if not artifact:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="FounderGate signed approval artifact required for revocation.",
        )
    founder_gate = _get_founder_gate(request)
    try:
        proposal = catalog.revoke(
            proposal_id,
            founder_gate=founder_gate,
            founder_artifact=artifact,
            expected_manifest_sha256=body.manifest_sha256,
            reason=body.reason,
        )
    except KeyError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=str(exc),
        ) from exc
    except PermissionError as exc:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=str(exc),
        ) from exc
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=str(exc),
        ) from exc
    return {"status": "ok", "founder_verified": True, "proposal": proposal.to_dict()}
