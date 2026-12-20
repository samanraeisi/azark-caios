"""Nightly evolution consolidation API router (Phase 3).

Strict non-autonomy invariant: this router NEVER auto-applies proposals to
live skills, playbooks, or system prompts.  Every passing candidate produced
by a nightly cycle is persisted with a tamper-evident SHA-256 hash strictly
as ``PENDING_OWNER_APPROVAL``.  Owner approval via
``POST /api/v1/evolution/proposals/{proposal_id}/approve`` requires ADMIN role,
an explicit review reason, and a matching ``expected_sha256``; even then it
only transitions the stored proposal record to ``APPROVED`` without mutating
any live catalog files.
"""

from __future__ import annotations

import json
import logging
import os
import re
import threading
from pathlib import Path
from typing import Any, List, Optional

from fastapi import APIRouter, Depends, HTTPException, Path as FastAPIPath, Query, status
from pydantic import BaseModel, Field, field_validator

from core.evolution.models import (
    EpisodicTrace,
    EvolutionProposal,
    NightlyCycleReport,
    ProposalTamperError,
)
from core.evolution.pipeline import FileProposalStore, NightlyEvolutionPipeline
from core.security.api_auth import AuthPrincipal, Role, require_role

logger = logging.getLogger("AZARK.API.Evolution")

ENV_EVOLUTION_STATE_DIR = "AZARK_EVOLUTION_STATE_DIR"
DEFAULT_STORE_FILENAME = "evolution_proposals.json"
DEFAULT_MAX_TRACES_PER_CYCLE = 500
DEFAULT_MAX_PROPOSALS_PER_CYCLE = 20
DEFAULT_MAX_RUNTIME_SECONDS = 300.0
HARD_MAX_TRACES_PER_CYCLE = 5000
HARD_MAX_PROPOSALS_PER_CYCLE = 100
HARD_MAX_RUNTIME_SECONDS = 600.0

_VALID_PROPOSAL_STATUSES = frozenset(
    {"PENDING_OWNER_APPROVAL", "APPROVED", "REJECTED", "EXPIRED"}
)
_SAFE_ID_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$")

router = APIRouter(prefix="/api/v1/evolution", tags=["evolution"])

READ_AUTH = require_role(Role.READ)
ADMIN_AUTH = require_role(Role.ADMIN)

_PIPELINE_LOCK = threading.RLock()
_PIPELINE: Optional[NightlyEvolutionPipeline] = None
_LAST_CYCLE_REPORT: Optional[NightlyCycleReport] = None


def default_evolution_state_dir() -> Path:
    """Return the cross-platform app-data directory for nightly evolution state."""
    explicit = os.getenv(ENV_EVOLUTION_STATE_DIR, "").strip()
    if explicit:
        return Path(explicit).expanduser()
    if os.name == "nt":
        local_app_data = os.getenv("LOCALAPPDATA", "").strip()
        if local_app_data:
            return Path(local_app_data) / "azark-core" / "evolution"
    xdg_data_home = os.getenv("XDG_DATA_HOME", "").strip()
    if xdg_data_home:
        return Path(xdg_data_home) / "azark-core" / "evolution"
    return Path(__file__).resolve().parents[2] / ".azark_evolution_state"


def _build_default_pipeline() -> NightlyEvolutionPipeline:
    store_path = default_evolution_state_dir() / DEFAULT_STORE_FILENAME
    store = FileProposalStore(store_path)
    return NightlyEvolutionPipeline(
        proposal_store=store,
        max_traces_per_cycle=DEFAULT_MAX_TRACES_PER_CYCLE,
        max_proposals_per_cycle=DEFAULT_MAX_PROPOSALS_PER_CYCLE,
        max_runtime_seconds=DEFAULT_MAX_RUNTIME_SECONDS,
    )


def get_nightly_evolution_pipeline() -> NightlyEvolutionPipeline:
    """Return the active nightly evolution pipeline (lazy durable default)."""
    global _PIPELINE
    with _PIPELINE_LOCK:
        if _PIPELINE is None:
            _PIPELINE = _build_default_pipeline()
        return _PIPELINE


def set_nightly_evolution_pipeline(pipeline: Optional[NightlyEvolutionPipeline]) -> None:
    """Replace the active nightly evolution pipeline runtime seam."""
    global _PIPELINE, _LAST_CYCLE_REPORT
    with _PIPELINE_LOCK:
        _PIPELINE = pipeline
        _LAST_CYCLE_REPORT = None


def reset_nightly_evolution_pipeline() -> None:
    """Clear the active pipeline so the next access rebuilds from current env config."""
    set_nightly_evolution_pipeline(None)


def _record_last_cycle_report(report: NightlyCycleReport) -> None:
    global _LAST_CYCLE_REPORT
    with _PIPELINE_LOCK:
        _LAST_CYCLE_REPORT = report.model_copy(deep=True)


def _get_last_cycle_report(pipeline: NightlyEvolutionPipeline) -> Optional[NightlyCycleReport]:
    with _PIPELINE_LOCK:
        if _LAST_CYCLE_REPORT is not None:
            return _LAST_CYCLE_REPORT.model_copy(deep=True)

    store = getattr(pipeline, "proposal_store", None)
    store_path = getattr(store, "path", None)
    if isinstance(store_path, Path) and store_path.is_file():
        try:
            raw = json.loads(store_path.read_text(encoding="utf-8"))
            cycles = raw.get("cycles") if isinstance(raw, dict) else None
            if isinstance(cycles, dict) and cycles:
                reports = [NightlyCycleReport.model_validate(item) for item in cycles.values()]
                reports.sort(
                    key=lambda item: (item.finished_at or item.started_at, item.cycle_id),
                    reverse=True,
                )
                return reports[0]
        except Exception as exc:
            logger.warning("Failed reading last evolution cycle report: %s", exc)

    completed = getattr(pipeline, "_completed_cycles", None)
    if isinstance(completed, dict) and completed:
        reports = [item for item in completed.values() if isinstance(item, NightlyCycleReport)]
        if reports:
            reports.sort(
                key=lambda item: (item.finished_at or item.started_at, item.cycle_id),
                reverse=True,
            )
            return reports[0].model_copy(deep=True)

    return None


def _resolve_store_path(pipeline: NightlyEvolutionPipeline) -> Optional[str]:
    store = getattr(pipeline, "proposal_store", None)
    path = getattr(store, "path", None)
    return str(path) if path is not None else None


class ProposalCounts(BaseModel):
    pending_owner_approval: int = 0
    approved: int = 0
    rejected: int = 0
    expired: int = 0
    total: int = 0


class EvolutionStatusResponse(BaseModel):
    ready: bool = True
    non_autonomous: bool = True
    auto_apply_enabled: bool = False
    store_path: Optional[str] = None
    counts: ProposalCounts
    last_cycle_report: Optional[NightlyCycleReport] = None


class EvolutionProposalsResponse(BaseModel):
    proposals: List[EvolutionProposal]
    count: int


class EvolutionCycleRunRequest(BaseModel):
    cycle_id: str = Field(..., min_length=1, max_length=128)
    traces: Optional[List[EpisodicTrace]] = None
    max_traces_per_cycle: Optional[int] = Field(
        default=None, ge=0, le=HARD_MAX_TRACES_PER_CYCLE
    )
    max_proposals_per_cycle: Optional[int] = Field(
        default=None, ge=0, le=HARD_MAX_PROPOSALS_PER_CYCLE
    )
    max_runtime_seconds: Optional[float] = Field(
        default=None, ge=0.0, le=HARD_MAX_RUNTIME_SECONDS
    )

    @field_validator("cycle_id", mode="before")
    @classmethod
    def _validate_cycle_id(cls, value: Any) -> Any:
        if not isinstance(value, str):
            return value
        cleaned = value.strip()
        if not _SAFE_ID_PATTERN.fullmatch(cleaned):
            raise ValueError("cycle_id must be a safe non-empty identifier.")
        return cleaned


class EvolutionCycleRunResponse(BaseModel):
    cycle_id: str
    report: NightlyCycleReport
    proposals: List[EvolutionProposal]
    non_autonomous: bool = True
    auto_applied: bool = False


class ProposalApproveRequest(BaseModel):
    expected_sha256: str = Field(..., min_length=1, max_length=128)
    reason: str = Field(..., min_length=1, max_length=1000)

    @field_validator("expected_sha256", "reason", mode="before")
    @classmethod
    def _strip_required_text(cls, value: Any) -> Any:
        return value.strip() if isinstance(value, str) else value


class ProposalRejectRequest(BaseModel):
    reason: str = Field(..., min_length=1, max_length=1000)

    @field_validator("reason", mode="before")
    @classmethod
    def _strip_required_reason(cls, value: Any) -> Any:
        return value.strip() if isinstance(value, str) else value


class ProposalReviewResponse(BaseModel):
    proposal: EvolutionProposal
    auto_applied: bool = False


def _validate_proposal_id(proposal_id: str) -> str:
    cleaned = str(proposal_id or "").strip()
    if not _SAFE_ID_PATTERN.fullmatch(cleaned):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Invalid proposal identifier.",
        )
    return cleaned


@router.get(
    "/status",
    response_model=EvolutionStatusResponse,
    summary="Read nightly evolution pipeline status and proposal counts",
)
async def get_evolution_status(
    pipeline: NightlyEvolutionPipeline = Depends(get_nightly_evolution_pipeline),
    _principal: AuthPrincipal = Depends(READ_AUTH),
) -> EvolutionStatusResponse:
    """Return pipeline readiness, proposal status counts, and last cycle report summary."""
    try:
        proposals = pipeline.list_proposals()
    except ValueError as exc:
        logger.warning("Evolution store unavailable during status read: %s", exc)
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Evolution proposal store is unreadable.",
        ) from exc

    pending = 0
    approved = 0
    rejected = 0
    expired = 0
    for item in proposals:
        if item.status == "PENDING_OWNER_APPROVAL":
            pending += 1
        elif item.status == "APPROVED":
            approved += 1
        elif item.status == "REJECTED":
            rejected += 1
        elif item.status == "EXPIRED":
            expired += 1

    counts = ProposalCounts(
        pending_owner_approval=pending,
        approved=approved,
        rejected=rejected,
        expired=expired,
        total=len(proposals),
    )
    return EvolutionStatusResponse(
        ready=True,
        non_autonomous=True,
        auto_apply_enabled=False,
        store_path=_resolve_store_path(pipeline),
        counts=counts,
        last_cycle_report=_get_last_cycle_report(pipeline),
    )


@router.get(
    "/proposals",
    response_model=EvolutionProposalsResponse,
    summary="List nightly evolution proposals",
)
async def list_evolution_proposals(
    status_filter: Optional[str] = Query(default=None, alias="status"),
    pipeline: NightlyEvolutionPipeline = Depends(get_nightly_evolution_pipeline),
    _principal: AuthPrincipal = Depends(READ_AUTH),
) -> EvolutionProposalsResponse:
    """List persisted evolution proposals, optionally filtered by status."""
    normalized_status: Optional[str] = None
    if status_filter is not None and status_filter.strip():
        normalized_status = status_filter.strip().upper()
        if normalized_status not in _VALID_PROPOSAL_STATUSES:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=(
                    f"Invalid proposal status filter: {normalized_status}. "
                    f"Expected one of {sorted(_VALID_PROPOSAL_STATUSES)}."
                ),
            )
    try:
        proposals = pipeline.list_proposals(status=normalized_status)
    except ValueError as exc:
        logger.warning("Evolution store unavailable during proposal list: %s", exc)
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Evolution proposal store is unreadable.",
        ) from exc
    return EvolutionProposalsResponse(proposals=proposals, count=len(proposals))


@router.post(
    "/cycles/run",
    response_model=EvolutionCycleRunResponse,
    summary="Trigger one budget-capped, idempotent nightly evolution cycle",
)
async def run_evolution_cycle(
    payload: EvolutionCycleRunRequest,
    pipeline: NightlyEvolutionPipeline = Depends(get_nightly_evolution_pipeline),
    _principal: AuthPrincipal = Depends(ADMIN_AUTH),
) -> EvolutionCycleRunResponse:
    """Execute one idempotent nightly evolution cycle (strictly non-autonomous).

    Passing candidates are hashed and persisted only as
    ``PENDING_OWNER_APPROVAL``.  Caller-supplied budget overrides can only
    tighten (never exceed) the active pipeline's configured caps.
    """
    has_overrides = (
        payload.traces is not None
        or payload.max_traces_per_cycle is not None
        or payload.max_proposals_per_cycle is not None
        or payload.max_runtime_seconds is not None
    )

    if has_overrides:
        effective_max_traces = (
            min(payload.max_traces_per_cycle, pipeline.max_traces_per_cycle)
            if payload.max_traces_per_cycle is not None
            else pipeline.max_traces_per_cycle
        )
        effective_max_proposals = (
            min(payload.max_proposals_per_cycle, pipeline.max_proposals_per_cycle)
            if payload.max_proposals_per_cycle is not None
            else pipeline.max_proposals_per_cycle
        )
        effective_max_runtime = (
            min(payload.max_runtime_seconds, pipeline.max_runtime_seconds)
            if payload.max_runtime_seconds is not None
            else pipeline.max_runtime_seconds
        )
        runner = NightlyEvolutionPipeline(
            trace_source=pipeline.trace_source if payload.traces is None else None,
            traces=payload.traces,
            consolidator_fn=pipeline.consolidator_fn,
            eval_gate=pipeline.eval_gate,
            proposal_store=pipeline.proposal_store,
            max_traces_per_cycle=effective_max_traces,
            max_proposals_per_cycle=effective_max_proposals,
            max_runtime_seconds=effective_max_runtime,
        )
    else:
        runner = pipeline

    try:
        report = runner.run_cycle(cycle_id=payload.cycle_id)
        cycle_proposals = runner.proposals_for_cycle(payload.cycle_id)
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(exc),
        ) from exc

    _record_last_cycle_report(report)
    return EvolutionCycleRunResponse(
        cycle_id=report.cycle_id,
        report=report,
        proposals=cycle_proposals,
        non_autonomous=True,
        auto_applied=False,
    )


@router.post(
    "/proposals/{proposal_id}/approve",
    response_model=ProposalReviewResponse,
    summary="Approve a pending evolution proposal (SHA-256 verified, no live mutation)",
)
async def approve_evolution_proposal(
    payload: ProposalApproveRequest,
    proposal_id: str = FastAPIPath(..., min_length=1, max_length=128),
    pipeline: NightlyEvolutionPipeline = Depends(get_nightly_evolution_pipeline),
    principal: AuthPrincipal = Depends(ADMIN_AUTH),
) -> ProposalReviewResponse:
    """Approve a ``PENDING_OWNER_APPROVAL`` proposal after SHA-256 verification.

    Fails closed with HTTP 409 on content tampering or ``expected_sha256``
    mismatch.  Never mutates live skills, playbooks, or prompts.
    """
    validated_id = _validate_proposal_id(proposal_id)
    owner_id = principal.principal_id or principal.actor
    try:
        proposal = pipeline.approve_proposal(
            validated_id,
            owner_id=owner_id,
            reason=payload.reason,
            expected_sha256=payload.expected_sha256,
        )
    except KeyError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Evolution proposal not found: {validated_id}",
        ) from exc
    except ProposalTamperError as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=str(exc),
        ) from exc
    except ValueError as exc:
        error_text = str(exc)
        code = (
            status.HTTP_409_CONFLICT
            if "not pending" in error_text.lower()
            else status.HTTP_400_BAD_REQUEST
        )
        raise HTTPException(status_code=code, detail=error_text) from exc

    return ProposalReviewResponse(proposal=proposal, auto_applied=False)


@router.post(
    "/proposals/{proposal_id}/reject",
    response_model=ProposalReviewResponse,
    summary="Reject a pending evolution proposal",
)
async def reject_evolution_proposal(
    payload: ProposalRejectRequest,
    proposal_id: str = FastAPIPath(..., min_length=1, max_length=128),
    pipeline: NightlyEvolutionPipeline = Depends(get_nightly_evolution_pipeline),
    principal: AuthPrincipal = Depends(ADMIN_AUTH),
) -> ProposalReviewResponse:
    """Reject a ``PENDING_OWNER_APPROVAL`` proposal with an explicit owner reason."""
    validated_id = _validate_proposal_id(proposal_id)
    owner_id = principal.principal_id or principal.actor
    try:
        proposal = pipeline.reject_proposal(
            validated_id,
            owner_id=owner_id,
            reason=payload.reason,
        )
    except KeyError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Evolution proposal not found: {validated_id}",
        ) from exc
    except ValueError as exc:
        error_text = str(exc)
        code = (
            status.HTTP_409_CONFLICT
            if "not pending" in error_text.lower()
            else status.HTTP_400_BAD_REQUEST
        )
        raise HTTPException(status_code=code, detail=error_text) from exc

    return ProposalReviewResponse(proposal=proposal, auto_applied=False)


__all__ = [
    "ADMIN_AUTH",
    "ENV_EVOLUTION_STATE_DIR",
    "READ_AUTH",
    "default_evolution_state_dir",
    "get_nightly_evolution_pipeline",
    "reset_nightly_evolution_pipeline",
    "router",
    "set_nightly_evolution_pipeline",
]
