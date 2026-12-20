from __future__ import annotations

import logging
from typing import Any, Dict, Optional

from fastapi import APIRouter, Body, Depends, HTTPException, Query, Request, status
from pydantic import BaseModel, Field

from core.distillation.collector import TraceCollector
from core.distillation.evaluator import (
    EvaluationSummary,
    StudentEvaluator,
    StudentPromotionRegistry,
    get_student_evaluator,
    get_student_registry,
)
from core.distillation.schemas import DistillationDomain
from core.distillation.store import DistillationStore
from core.security.api_auth import AuthPrincipal, Role, require_role
from core.security.execution_context import TrustedExecutionRegistry
from core.security.founder_gate import FounderGate

logger = logging.getLogger("AZARK.API.DistillationLifecycle")

router = APIRouter(prefix="/api/v1/distillation", tags=["Distillation Lifecycle"])
READ_AUTH = require_role(Role.READ)
OPERATOR_AUTH = require_role(Role.OPERATOR)
ADMIN_AUTH = require_role(Role.ADMIN)


class TraceIngestRequest(BaseModel):
    domain: DistillationDomain
    prompt: str = Field(min_length=1, max_length=12000)
    response: str = Field(max_length=24000)
    teacher_model: str = Field(default="qwen3.8-27b", max_length=128)
    system_prompt: Optional[str] = None
    metadata: Optional[Dict[str, Any]] = None


def _get_evaluator() -> StudentEvaluator:
    return get_student_evaluator()


def _get_registry() -> StudentPromotionRegistry:
    return get_student_registry()


def _get_founder_gate(request: Request) -> FounderGate:
    """FounderGate for distillation lifecycle actions (fail-closed by default)."""
    gate = getattr(request.app.state, "founder_gate", None) if request is not None else None
    if isinstance(gate, FounderGate):
        return gate
    registry = getattr(request.app.state, "founder_registry", None) if request is not None else None
    if not isinstance(registry, TrustedExecutionRegistry):
        registry = TrustedExecutionRegistry()
        request.app.state.founder_registry = registry
    gate = FounderGate.from_env(registry)
    request.app.state.founder_gate = gate
    return gate


def _require_founder_artifact(body: Dict[str, Any]) -> Any:
    artifact = body.get("founder_artifact") or body.get("founder_approval")
    if not artifact:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=(
                "FounderGate signed approval artifact required "
                "(owner_approved boolean alone is not sufficient)."
            ),
        )
    return artifact


def _get_store(request: Request) -> DistillationStore:
    store = getattr(request.app.state, "distillation_store", None)
    if not isinstance(store, DistillationStore):
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Distillation storage is not initialized.",
        )
    return store


@router.get("/training/runs")
async def list_training_runs(
    request: Request,
    _principal: AuthPrincipal = Depends(READ_AUTH),
) -> Dict[str, Any]:
    from core.distillation.trainer import EMPLOYEE_ROLES, get_student_trainer

    trainer = get_student_trainer()
    runs = trainer.list_runs()
    registry = _get_registry()
    state = registry.get_state()
    base_models = trainer.list_available_base_models()

    return {
        "status": "ok",
        "runs": runs,
        "active_student": state["active_student"],
        "baseline_model": state["baseline_model"],
        "available_base_models": base_models,
        "employee_roles": EMPLOYEE_ROLES,
    }


@router.post("/training/start")
async def start_training(
    request: Request,
    body: Dict[str, Any],
    _principal: AuthPrincipal = Depends(OPERATOR_AUTH),
) -> Dict[str, Any]:
    from core.distillation.trainer import TrainingRunRequest, get_student_trainer

    trainer = get_student_trainer()
    try:
        req = TrainingRunRequest(**body)
        run = await trainer.start_training_async(req)
    except (ValueError, FileNotFoundError) as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(exc),
        ) from exc
    return {"status": "ok", "run": run.model_dump(mode="json")}


@router.post("/traces/ingest")
async def ingest_distillation_trace(
    body: TraceIngestRequest,
    request: Request,
    _principal: AuthPrincipal = Depends(OPERATOR_AUTH),
) -> Dict[str, Any]:
    store = _get_store(request)
    try:
        trace = await TraceCollector(store).collect(
            body.domain,
            body.prompt,
            body.response,
            system_prompt=body.system_prompt,
            metadata=body.metadata,
            teacher_model=body.teacher_model,
        )
    except Exception as exc:
        logger.exception("Distillation trace ingestion failed.")
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Distillation trace ingestion failed.",
        ) from exc
    return {
        "status": "ok",
        "trace": {
            "trace_id": str(trace.trace_id),
            "domain": trace.domain,
            "accepted": trace.accepted,
            "quality_score": trace.quality_score,
            "rejection_reason": trace.rejection_reason,
        },
    }


@router.post("/traces/purge-synthetic")
async def purge_synthetic_traces(
    request: Request,
    _principal: AuthPrincipal = Depends(ADMIN_AUTH),
) -> Dict[str, Any]:
    store = _get_store(request)
    try:
        deleted_count = await store.purge_synthetic_test_traces()
    except Exception as exc:
        logger.exception("Synthetic distillation trace purge failed.")
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Synthetic distillation trace purge failed.",
        ) from exc
    return {"status": "ok", "deleted_count": deleted_count}


@router.post("/eval/run")
async def run_evaluation(
    request: Request,
    body: Dict[str, Any],
    _principal: AuthPrincipal = Depends(OPERATOR_AUTH),
) -> Dict[str, Any]:
    evaluator = _get_evaluator()
    registry = _get_registry()

    employee_role = body.get("employee_role")
    candidate_model = body.get("candidate_model")
    if employee_role is not None and not isinstance(employee_role, str):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="employee_role must be a string.",
        )
    if not candidate_model and employee_role:
        from core.distillation.trainer import EMPLOYEE_ROLES

        role = EMPLOYEE_ROLES.get(employee_role)
        if role is None:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Unsupported employee role: {employee_role}",
            )
        candidate_model = role["default_tag"]
    if not candidate_model:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="candidate_model is required",
        )

    baseline_model = body.get("baseline_model") or registry.get_state()["baseline_model"]
    sample_limit = body.get("sample_limit", 3)

    try:
        evaluation: EvaluationSummary = await evaluator.evaluate_models(
            candidate_model=candidate_model,
            baseline_model=baseline_model,
            sample_limit=sample_limit,
            employee_role=employee_role,
        )
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(exc),
        ) from exc
    except Exception as exc:
        logger.exception("Evaluation failed")
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=f"Evaluation failed: {exc}",
        ) from exc

    registry.record_evaluation(evaluation)

    return {
        "status": "ok",
        "evaluation": {
            "eval_id": evaluation.eval_id,
            "created_at": evaluation.created_at,
            "candidate_model": evaluation.candidate_model,
            "baseline_model": evaluation.baseline_model,
            "candidate_score": evaluation.candidate_score,
            "baseline_score": evaluation.baseline_score,
            "delta": evaluation.delta,
            "passed_gate": evaluation.passed_gate,
            "requires_owner_approval": evaluation.requires_owner_approval,
            "suite_scores": evaluation.suite_scores,
            "details": evaluation.details,
            "employee_role": evaluation.employee_role,
        },
    }


@router.get("/eval/history")
async def get_evaluation_history(
    request: Request,
    limit: int = Query(default=20, ge=1, le=200),
    _principal: AuthPrincipal = Depends(READ_AUTH),
) -> Dict[str, Any]:
    registry = _get_registry()
    state = registry.get_state()
    items = state["eval_history"][-limit:]
    return {
        "status": "ok",
        "items": list(reversed(items)),
        "active_student": state["active_student"],
        "baseline_model": state["baseline_model"],
    }


@router.post("/promote")
async def promote_student(
    request: Request,
    body: Dict[str, Any],
    _principal: AuthPrincipal = Depends(ADMIN_AUTH),
) -> Dict[str, Any]:
    registry = _get_registry()

    eval_id = body.get("eval_id")
    if not eval_id:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="eval_id is required",
        )

    # Cryptographic FounderGate grant is mandatory at the HTTP boundary:
    # a boolean owner_approved flag alone is always rejected (403).
    founder_artifact = _require_founder_artifact(body)
    candidate_model_digest = body.get("candidate_model_digest")
    try:
        bindings = registry.promotion_bindings(eval_id)
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=str(exc),
        ) from exc
    if candidate_model_digest is not None and (
        not isinstance(candidate_model_digest, str)
        or candidate_model_digest != bindings["candidate_model_digest"]
    ):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Candidate model digest does not match the registered evaluation.",
        )
    runtime_target = body.get("runtime_target")
    if runtime_target is not None and runtime_target != bindings["runtime_target"]:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Runtime target does not match the registered promotion target.",
        )

    founder_gate = _get_founder_gate(request)
    try:
        result = registry.promote(
            eval_id=eval_id,
            owner_approved=False,
            founder_gate=founder_gate,
            founder_artifact=founder_artifact,
            candidate_model_digest=candidate_model_digest,
        )
    except PermissionError as exc:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=str(exc),
        ) from exc
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=str(exc),
        ) from exc

    return {"status": "ok", **result}


@router.post("/rollback")
async def rollback_student(
    request: Request,
    body: Dict[str, Any] = Body(default_factory=dict),
    _principal: AuthPrincipal = Depends(ADMIN_AUTH),
) -> Dict[str, Any]:
    registry = _get_registry()
    founder_artifact = _require_founder_artifact(body or {})
    candidate_model_digest = (body or {}).get("candidate_model_digest")
    bindings = registry.rollback_bindings()
    if candidate_model_digest is not None and (
        not isinstance(candidate_model_digest, str)
        or candidate_model_digest != bindings["candidate_model_digest"]
    ):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Candidate model digest does not match the active student.",
        )
    runtime_target = (body or {}).get("runtime_target")
    if runtime_target is not None and runtime_target != bindings["runtime_target"]:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Runtime target does not match the active student.",
        )
    founder_gate = _get_founder_gate(request)
    try:
        result = registry.rollback(
            founder_gate=founder_gate,
            founder_artifact=founder_artifact,
            candidate_model_digest=candidate_model_digest,
        )
    except PermissionError as exc:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=str(exc),
        ) from exc
    return {"status": "ok", **result}