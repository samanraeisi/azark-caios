"""
AZARK OS — Cognitive Engine (azark-cogd) Control-Plane Router (Phase P3.5).

Exposes fail-closed HTTP endpoints over the local gRPC-over-UDS/loopback-TCP
``CogdClient`` behind existing RBAC tiers (READ/OPERATOR/ADMIN).
Zero fabricated scores or fallback activations when ``azark-cogd`` is offline.
"""

from __future__ import annotations

import asyncio
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Depends, HTTPException, status
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from core.cognitive import (
    CONSOLIDATION_STATUS_FAILED,
    CONSOLIDATION_STATUS_OFFLINE,
    DIGEST256_LEN,
    GRAPH_DOMAIN_COGNITIVE_GRAPH,
    SESSION_ID_LEN,
    CogdClient,
    CogdStatus,
    CogdUnavailableError,
    CogdValidationError,
    get_advisory_bridge,
    get_cogd_client,
    get_consolidation_runner,
)
from core.security.api_auth import AuthPrincipal, Role, require_role

router = APIRouter(prefix="/api/v1/cognitive", tags=["Cognitive Engine"])

OVERVIEW_HEALTH_TIMEOUT_S = 0.05

READ_AUTH = require_role(Role.READ)
OPERATOR_AUTH = require_role(Role.OPERATOR)
ADMIN_AUTH = require_role(Role.ADMIN)


def _get_client() -> CogdClient:
    return get_cogd_client()


def _parse_hex_bytes(raw: str, *, expected_len: int, field_name: str) -> bytes:
    cleaned = raw.strip()
    if not cleaned:
        raise CogdValidationError(f"{field_name} must not be empty hex string")
    try:
        decoded = bytes.fromhex(cleaned)
    except ValueError as exc:
        raise CogdValidationError(f"{field_name} must be valid hex") from exc
    if len(decoded) != expected_len:
        raise CogdValidationError(
            f"{field_name} must decode to exactly {expected_len} bytes "
            f"({expected_len * 2} hex chars), got {len(decoded)} bytes"
        )
    return decoded


def _serialize_status(st: CogdStatus) -> Dict[str, Any]:
    return {
        "available": st.available,
        "transport": st.transport,
        "endpoint": st.endpoint,
        "graph_version": st.graph_version,
        "graph_digest": st.graph_digest,
        "active_sessions": st.active_sessions,
        "read_only_advisory": True,
        "baseline_vram_mb": 0,
        "engine_version": st.engine_version,
        "protocol_version": st.protocol_version,
        "reason": st.reason,
    }


def collect_cognitive_engine_overview(
    *,
    timeout_s: float = OVERVIEW_HEALTH_TIMEOUT_S,
) -> Dict[str, Any]:
    """Bounded (~50ms) truthful health snapshot for /api/v1/overview.

    Never raises and never fabricates graph metrics when azark-cogd is offline.
    """
    try:
        st = get_cogd_client().health_check(timeout_s=timeout_s)
        payload = _serialize_status(st)
        payload["data_state"] = "real" if st.available else "unavailable"
        return payload
    except Exception as exc:
        return {
            "available": False,
            "data_state": "unavailable",
            "transport": "unknown",
            "endpoint": "",
            "graph_version": None,
            "graph_digest": None,
            "active_sessions": None,
            "read_only_advisory": True,
            "baseline_vram_mb": 0,
            "engine_version": "",
            "protocol_version": "",
            "reason": f"probe_error:{type(exc).__name__}",
        }


class WaveExecuteRequest(BaseModel):
    session_id: str = Field(..., description="16-byte session ID encoded as 32 hex chars")
    trace_id: str = Field(..., min_length=1, max_length=256)
    entry_node_id: int = Field(default=0, ge=0)
    input_vector: Optional[List[float]] = None
    resource_budget: Optional[Dict[str, Any]] = None
    advisory_priors: Optional[List[Dict[str, Any]]] = None


class MemoryQueryRequest(BaseModel):
    session_id: str = Field(..., description="16-byte session ID encoded as 32 hex chars")
    query_text: str = Field(..., max_length=4096)
    target_node_id: int = Field(default=0, ge=0)
    source_domain: int = Field(default=GRAPH_DOMAIN_COGNITIVE_GRAPH)
    max_priors: int = Field(default=4, ge=1, le=64)


class MemoryResetRequest(BaseModel):
    session_id: str = Field(..., description="16-byte session ID encoded as 32 hex chars")
    reason: str = Field(default="reset", max_length=512)


class VerifiedOutcomeRequest(BaseModel):
    receipt_id: str = Field(..., min_length=1, max_length=256)
    session_id: str = Field(..., description="16-byte session ID encoded as 32 hex chars")
    trace_id: str = Field(..., min_length=1, max_length=256)
    reward_signal: float = Field(..., description="Finite reward in [-1.0, 1.0]")
    verifier_id: str = Field(..., min_length=1, max_length=256)
    evidence_sha256: str = Field(..., description="Non-zero 32-byte digest encoded as 64 hex chars")
    policy_clearance_id: str = Field(..., min_length=1, max_length=256)
    verified_at_unix_ms: Optional[int] = Field(default=None, ge=0)
    proposed_synapse_ids: Optional[List[int]] = None


class SnapshotCreateRequest(BaseModel):
    snapshot_label: str = Field(..., min_length=1, max_length=256)
    reason: str = Field(default="", max_length=512)


class SnapshotRollbackRequest(BaseModel):
    snapshot_id: str = Field(..., min_length=1, max_length=256)
    reason: str = Field(default="", max_length=512)


class ConsolidationRunRequest(BaseModel):
    dry_run: bool = True
    confirm: bool = False
    min_verified_receipts: int = Field(default=3, ge=0, le=10000)
    decay_factor: float = Field(default=0.05, ge=0.0, le=1.0)
    prune_epsilon: float = Field(default=0.05, ge=0.0, le=10.0)
    max_allowed_regression: float = Field(default=0.0, ge=0.0, le=10.0)
    policy_clearance_id: str = Field(default="", max_length=256)
    reason: str = Field(default="", max_length=512)
    force_reject_for_test: bool = Field(
        default=False,
        description=(
            "Monotonic fail-safe switch: may only force ReplayGate rejection/ROLLED_BACK "
            "and can never bypass gates or produce applied=True."
        ),
    )


@router.get("/status", summary="Return live azark-cogd health status")
async def get_cognitive_status(
    client: CogdClient = Depends(_get_client),
    _principal: AuthPrincipal = Depends(READ_AUTH),
) -> Dict[str, Any]:
    st = await asyncio.to_thread(client.health_check)
    payload = _serialize_status(st)
    payload["advisory"] = get_advisory_bridge().get_metrics()
    payload["last_consolidation"] = get_consolidation_runner().get_last_report()
    return payload


@router.post("/wave", summary="Execute a bounded cognitive wave via azark-cogd")
async def execute_cognitive_wave(
    body: WaveExecuteRequest,
    client: CogdClient = Depends(_get_client),
    _principal: AuthPrincipal = Depends(OPERATOR_AUTH),
) -> Dict[str, Any]:
    try:
        session_id = _parse_hex_bytes(
            body.session_id,
            expected_len=SESSION_ID_LEN,
            field_name="session_id",
        )
        res = await asyncio.to_thread(
            client.execute_wave,
            session_id=session_id,
            trace_id=body.trace_id,
            entry_node_id=body.entry_node_id,
            input_vector=body.input_vector,
            resource_budget=body.resource_budget,
            advisory_priors=body.advisory_priors,
        )
    except CogdValidationError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(exc),
        ) from exc
    except CogdUnavailableError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=str(exc),
        ) from exc

    return {
        "session_id": res.session_id.hex(),
        "trace_id": res.trace_id,
        "steps_executed": res.steps_executed,
        "activated_node_ids": res.activated_node_ids,
        "output_payload": res.output_payload,
        "state_digest_hex": res.state_digest_hex,
        "node_scores": res.node_scores,
        "panicked_nodes": res.panicked_nodes,
        "budget_exhausted": res.budget_exhausted,
        "budget_exhaustion_reason": res.budget_exhaustion_reason,
        "estimated_memory_bytes": res.estimated_memory_bytes,
        "elapsed_us": res.elapsed_us,
        "graph_version": res.graph_version,
    }


@router.post("/memory/query", summary="Query read-only advisory memory priors")
async def query_cognitive_memory(
    body: MemoryQueryRequest,
    client: CogdClient = Depends(_get_client),
    _principal: AuthPrincipal = Depends(READ_AUTH),
) -> Dict[str, Any]:
    try:
        session_id = _parse_hex_bytes(
            body.session_id,
            expected_len=SESSION_ID_LEN,
            field_name="session_id",
        )
        priors = await asyncio.to_thread(
            client.query_memory_prior,
            session_id=session_id,
            query_text=body.query_text,
            target_node_id=body.target_node_id,
            source_domain=body.source_domain,
            max_priors=body.max_priors,
        )
    except CogdValidationError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(exc),
        ) from exc
    except CogdUnavailableError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=str(exc),
        ) from exc

    return {
        "read_only_advisory": True,
        "priors": [
            {
                "prior_id": p.prior_id,
                "domain": p.domain,
                "target_node": p.target_node,
                "score": p.score,
                "source_digest_hex": p.source_digest_hex,
                "summary": p.summary,
                "read_only_advisory": p.read_only_advisory,
            }
            for p in priors
        ],
    }


@router.post("/memory/reset", summary="Reset working memory for a single session")
async def reset_cognitive_memory(
    body: MemoryResetRequest,
    client: CogdClient = Depends(_get_client),
    _principal: AuthPrincipal = Depends(OPERATOR_AUTH),
) -> Dict[str, Any]:
    try:
        session_id = _parse_hex_bytes(
            body.session_id,
            expected_len=SESSION_ID_LEN,
            field_name="session_id",
        )
        res = await asyncio.to_thread(
            client.reset_session_memory,
            session_id=session_id,
            reason=body.reason,
        )
    except CogdValidationError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(exc),
        ) from exc
    except CogdUnavailableError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=str(exc),
        ) from exc

    return {
        "cleared": res.cleared,
        "sessions_affected": res.sessions_affected,
    }


@router.post("/outcome", summary="Commit a verified outcome receipt (ADMIN)")
async def commit_cognitive_outcome(
    body: VerifiedOutcomeRequest,
    client: CogdClient = Depends(_get_client),
    _principal: AuthPrincipal = Depends(ADMIN_AUTH),
) -> Dict[str, Any]:
    try:
        session_id = _parse_hex_bytes(
            body.session_id,
            expected_len=SESSION_ID_LEN,
            field_name="session_id",
        )
        evidence_sha256 = _parse_hex_bytes(
            body.evidence_sha256,
            expected_len=DIGEST256_LEN,
            field_name="evidence_sha256",
        )
        res = await asyncio.to_thread(
            client.commit_verified_outcome,
            receipt_id=body.receipt_id,
            session_id=session_id,
            trace_id=body.trace_id,
            reward_signal=body.reward_signal,
            verifier_id=body.verifier_id,
            evidence_sha256=evidence_sha256,
            policy_clearance_id=body.policy_clearance_id,
            verified_at_unix_ms=body.verified_at_unix_ms,
            proposed_synapse_ids=body.proposed_synapse_ids,
        )
    except CogdValidationError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(exc),
        ) from exc
    except CogdUnavailableError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=str(exc),
        ) from exc

    return {
        "accepted": res.accepted,
        "new_graph_version": res.new_graph_version,
        "rejection_reason": res.rejection_reason,
        "applied_updates": [
            {
                "update_id": u.update_id,
                "synapse_id": u.synapse_id,
                "delta_weight": u.delta_weight,
                "new_weight": u.new_weight,
                "new_confidence": u.new_confidence,
                "receipt_evidence_sha256": u.receipt_evidence_sha256.hex(),
                "provenance_sha256": u.provenance_sha256.hex(),
                "version": u.version,
            }
            for u in res.applied_updates
        ],
    }


@router.post("/snapshot", summary="Create a cognitive graph snapshot (ADMIN)")
async def create_cognitive_snapshot(
    body: SnapshotCreateRequest,
    client: CogdClient = Depends(_get_client),
    _principal: AuthPrincipal = Depends(ADMIN_AUTH),
) -> Dict[str, Any]:
    try:
        res = await asyncio.to_thread(
            client.create_snapshot,
            snapshot_label=body.snapshot_label,
            reason=body.reason,
        )
    except CogdValidationError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(exc),
        ) from exc
    except CogdUnavailableError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=str(exc),
        ) from exc

    return {
        "snapshot_id": res.snapshot_id,
        "graph_version": res.graph_version,
        "snapshot_sha256_hex": res.snapshot_sha256_hex,
    }


@router.post("/rollback", summary="Rollback cognitive graph to a snapshot (ADMIN)")
async def rollback_cognitive_snapshot(
    body: SnapshotRollbackRequest,
    client: CogdClient = Depends(_get_client),
    _principal: AuthPrincipal = Depends(ADMIN_AUTH),
) -> Dict[str, Any]:
    try:
        res = await asyncio.to_thread(
            client.rollback_snapshot,
            snapshot_id=body.snapshot_id,
            reason=body.reason,
        )
    except CogdValidationError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(exc),
        ) from exc
    except CogdUnavailableError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=str(exc),
        ) from exc

    return {
        "rolled_back": res.rolled_back,
        "restored_graph_version": res.restored_graph_version,
    }


@router.post("/consolidate", summary="Run Phase P5 cognitive consolidation (ADMIN)")
async def run_cognitive_consolidation(
    body: ConsolidationRunRequest,
    client: CogdClient = Depends(_get_client),
    _principal: AuthPrincipal = Depends(ADMIN_AUTH),
) -> Any:
    if not body.dry_run:
        if not body.confirm:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="dry_run=False requires confirm=True",
            )
        if not isinstance(body.policy_clearance_id, str) or not body.policy_clearance_id.strip():
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="dry_run=False requires a non-empty policy_clearance_id",
            )

    runner = get_consolidation_runner()
    try:
        report = await runner.run_async(
            dry_run=body.dry_run,
            confirm=body.confirm,
            min_verified_receipts=body.min_verified_receipts,
            decay_factor=body.decay_factor,
            prune_epsilon=body.prune_epsilon,
            max_allowed_regression=body.max_allowed_regression,
            policy_clearance_id=body.policy_clearance_id,
            reason=body.reason,
            force_reject_for_test=body.force_reject_for_test,
            source="manual_api",
            client=client,
        )
    except CogdValidationError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(exc),
        ) from exc

    payload = report.to_dict()
    if report.status in (CONSOLIDATION_STATUS_OFFLINE, CONSOLIDATION_STATUS_FAILED):
        return JSONResponse(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            content=payload,
        )
    return payload
