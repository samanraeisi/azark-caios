from __future__ import annotations

import logging
from typing import Any, List

from fastapi import APIRouter, Depends, HTTPException, Path, Request, status

from core.playbooks.engine import PlaybookEngine
from core.playbooks.registry import PlaybookRegistry
from core.playbooks.schemas import (
    PlaybookDocument,
    PlaybookPatchApprovalRequest,
    PlaybookPatchProposal,
    PlaybookSelfReviewRequest,
    PlaybookSelfReviewResult,
)
from core.security.api_auth import Role, require_role

logger = logging.getLogger("AZARK.API.Playbooks")

router = APIRouter(prefix="/api/v1/playbooks", tags=["Playbooks & Toolbox"])


def _get_playbook_engine(request: Request) -> PlaybookEngine:
    """Dependency to get or create PlaybookEngine from app state."""
    if not hasattr(request.app.state, "playbook_engine") or request.app.state.playbook_engine is None:
        request.app.state.playbook_engine = PlaybookEngine()
    return request.app.state.playbook_engine


@router.get(
    "/",
    response_model=List[PlaybookDocument],
    dependencies=[Depends(require_role(Role.READ))],
    summary="List all loaded playbooks and toolbox assets",
)
async def list_playbooks(request: Request) -> List[PlaybookDocument]:
    """
    Returns all loaded playbooks (seed + persisted) and their associated toolbox assets.
    """
    engine = _get_playbook_engine(request)
    return engine.registry.list_playbooks()


@router.get(
    "/toolbox",
    dependencies=[Depends(require_role(Role.READ))],
    summary="List all toolbox assets",
)
async def list_toolbox_assets(request: Request) -> List[Any]:
    """
    Returns all toolbox assets (seed + persisted manifest).
    """
    engine = _get_playbook_engine(request)
    return engine.registry.list_toolbox_assets()


@router.post(
    "/{playbook_id}/self-review",
    response_model=PlaybookSelfReviewResult,
    dependencies=[Depends(require_role(Role.OPERATOR))],
    summary="Run self-review against a playbook",
)
async def playbook_self_review(
    request: Request,
    payload: PlaybookSelfReviewRequest,
    playbook_id: str = Path(..., min_length=1, max_length=96, description="Playbook identifier"),
) -> PlaybookSelfReviewResult:
    """
    Runs PlaybookEngine.run_self_review against the given artifact text.
    Returns deterministic pass/fail with detailed check results and blockers.
    """
    engine = _get_playbook_engine(request)
    try:
        result = engine.run_self_review(playbook_id, payload.artifact_text, payload.metadata)
    except KeyError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Playbook not found: {playbook_id}",
        ) from exc
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(exc),
        ) from exc
    return result


@router.get(
    "/patches",
    response_model=List[PlaybookPatchProposal],
    dependencies=[Depends(require_role(Role.READ))],
    summary="List pending and approved patch proposals",
)
async def list_patch_proposals(request: Request) -> List[PlaybookPatchProposal]:
    """
    Returns all patch proposals (pending and approved).
    """
    engine = _get_playbook_engine(request)
    proposals: List[PlaybookPatchProposal] = []
    proposals_dir = engine.registry.proposals_dir
    if proposals_dir.is_dir():
        for path in proposals_dir.glob("*.json"):
            try:
                proposal = engine.registry.get_proposal(path.stem)
                proposals.append(proposal)
            except Exception as exc:
                logger.warning("Failed to load patch proposal %s: %s", path, exc)
    return proposals


@router.post(
    "/patches/{proposal_id}/approve",
    response_model=PlaybookDocument,
    dependencies=[Depends(require_role(Role.ADMIN))],
    summary="Approve a patch proposal (AZK-R15 owner-gated)",
)
async def approve_patch_proposal(
    request: Request,
    payload: PlaybookPatchApprovalRequest,
    proposal_id: str = Path(..., min_length=1, max_length=64, description="Proposal identifier"),
) -> PlaybookDocument:
    """
    Approves a playbook patch proposal.
    Requires explicit owner_approved=true (AZK-R15).
    Returns HTTP 403 if owner_approved is not True.
    """
    engine = _get_playbook_engine(request)
    if payload.owner_approved is not True:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="AZK-R15 requires explicit owner approval before changing a playbook.",
        )
    try:
        updated = engine.approve_patch(proposal_id, owner_approved=True)
    except KeyError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Patch proposal not found: {proposal_id}",
        ) from exc
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(exc),
        ) from exc
    except PermissionError as exc:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=str(exc),
        ) from exc
    except RuntimeError as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=str(exc),
        ) from exc
    return updated
