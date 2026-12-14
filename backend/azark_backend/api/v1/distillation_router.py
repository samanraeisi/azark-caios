from __future__ import annotations

import logging
from typing import Any, Dict, Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status

from core.distillation.harvester import HarvestAlreadyActiveError, TeacherHarvester
from core.distillation.schemas import (
    DistillationDomain,
    DistillationStatus,
    ExportRequest,
    HarvestRequest,
)
from core.distillation.store import DistillationStore
from core.security.api_auth import AuthPrincipal, Role, require_role

logger = logging.getLogger("AZARK.API.Distillation")

router = APIRouter(prefix="/api/v1/distillation", tags=["Distillation"])
READ_AUTH = require_role(Role.READ)
OPERATOR_AUTH = require_role(Role.OPERATOR)


def _get_runtime(request: Request) -> tuple[DistillationStore, TeacherHarvester]:
    store = getattr(request.app.state, "distillation_store", None)
    harvester = getattr(request.app.state, "distillation_harvester", None)
    if not isinstance(store, DistillationStore) or not isinstance(harvester, TeacherHarvester):
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Distillation storage and harvester are not initialized.",
        )
    return store, harvester


@router.get("/status")
async def get_distillation_status(
    request: Request,
    _principal: AuthPrincipal = Depends(READ_AUTH),
) -> Dict[str, Any]:
    store, harvester = _get_runtime(request)
    try:
        counts = await store.get_statistics()
    except Exception as exc:
        logger.exception("Could not read distillation status.")
        raise HTTPException(status_code=503, detail="Distillation status is unavailable.") from exc
    response = DistillationStatus(
        total_traces=counts["total_traces"],
        accepted_traces=counts["accepted_traces"],
        rejected_traces=counts["rejected_traces"],
        by_domain=counts["by_domain"],
        latest_export_path=counts["latest_export_path"],
        active_harvest=harvester.active,
    )
    return response.model_dump(mode="json")


@router.get("/traces")
async def list_distillation_traces(
    request: Request,
    limit: int = Query(default=20, ge=1, le=500),
    accepted_only: bool = Query(default=True),
    domain: Optional[DistillationDomain] = Query(default=None),
    _principal: AuthPrincipal = Depends(READ_AUTH),
) -> Dict[str, Any]:
    store, _harvester = _get_runtime(request)
    try:
        items = await store.query_traces(
            limit=limit,
            accepted_only=accepted_only,
            domain=domain.value if domain else None,
        )
    except Exception as exc:
        logger.exception("Could not query distillation traces.")
        raise HTTPException(status_code=503, detail="Distillation traces are unavailable.") from exc
    return {"status": "ok", "items": [item.model_dump(mode="json") for item in items]}


@router.post("/harvest")
async def harvest_distillation_traces(
    body: HarvestRequest,
    request: Request,
    _principal: AuthPrincipal = Depends(OPERATOR_AUTH),
) -> Dict[str, Any]:
    _store, harvester = _get_runtime(request)
    try:
        result = await harvester.harvest(body.domain, body.count)
    except HarvestAlreadyActiveError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    except Exception as exc:
        logger.exception("Distillation harvest failed.")
        raise HTTPException(status_code=503, detail="Distillation harvest failed.") from exc
    return {"status": "ok", **result.model_dump()}


@router.post("/export")
async def export_distillation_traces(
    body: ExportRequest,
    request: Request,
    _principal: AuthPrincipal = Depends(OPERATOR_AUTH),
) -> Dict[str, Any]:
    store, _harvester = _get_runtime(request)
    try:
        path, count = await store.export_chatml_jsonl(
            domain=body.domain,
            min_quality=body.min_quality,
        )
    except Exception as exc:
        logger.exception("Distillation export failed.")
        raise HTTPException(status_code=503, detail="Distillation export failed.") from exc
    return {
        "status": "ok",
        "export_path": str(path),
        "exported_count": count,
        "format": "chatml_jsonl",
    }
