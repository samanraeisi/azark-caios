"""Authenticated API for isolated frontend redesign runs and HITL review."""

# FastAPI dependency calls in endpoint defaults are the standard injection pattern.
# ruff: noqa: B008

from __future__ import annotations

import asyncio
import inspect
import json
import logging
import re
import threading
from collections.abc import AsyncIterator, Callable
from pathlib import Path, PurePosixPath, PureWindowsPath
from typing import Any, Literal
from urllib.parse import unquote

from fastapi import APIRouter, Depends, HTTPException, Request, status
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, ConfigDict, Field, StrictBool, field_validator

from core.redesign.models import RedesignRun, RedesignRunStatus, RedesignTaskSpec
from core.redesign.pipeline import FrontendRedesignOrchestrator
from core.security.api_auth import AuthPrincipal, Role, require_role
from core.skills.loader import SkillRegistry

logger = logging.getLogger("AZARK.API.FrontendRedesign")

router = APIRouter(prefix="/api/v1/redesign", tags=["Frontend Redesign"])

READ_AUTH = require_role(Role.READ)
OPERATOR_AUTH = require_role(Role.OPERATOR)
OWNER_AUTH = require_role(Role.ADMIN)

REPOSITORY_ROOT = Path(__file__).resolve().parents[4]
REDESIGN_SKILLS_DIR = (
    REPOSITORY_ROOT
    / "backend"
    / "azark_backend"
    / "core"
    / "skills"
    / "redesign_catalog"
)
REQUIRED_MCP_SERVERS = (
    "codebase_memory",
    "shadcn_registry",
    "chrome_devtools_slim",
    "context7_docs",
    "playwright_rw",
)

_REPO_TARGET_RE = re.compile(r"^[A-Za-z0-9._/-]+$")
_STAGE_NUMBERS = {
    "isolate": 1,
    "discovery": 2,
    "openspec_design": 3,
    "skill_compilation": 4,
    "contract_lock": 5,
    "slice_redesign": 6,
    "verification": 7,
    "hitl_gate": 8,
}

TaskBuilder = Callable[["RedesignStartRequest"], RedesignTaskSpec]


class RedesignStartRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    target_slice: str = Field(min_length=1, max_length=240)
    goal: str = Field(default="", max_length=12000)
    dry_run: StrictBool = True
    model_profile: Literal["auto", "fast", "deep"] = "auto"

    @field_validator("target_slice")
    @classmethod
    def target_slice_must_be_relative_and_confined(cls, value: str) -> str:
        target = value.strip()
        if not target or "\x00" in target:
            raise ValueError("target_slice must be a non-empty relative path.")
        candidate = target
        for _ in range(8):
            windows_path = PureWindowsPath(candidate)
            posix_path = PurePosixPath(candidate)
            if (
                windows_path.is_absolute()
                or windows_path.drive
                or posix_path.is_absolute()
                or candidate.startswith(("\\\\", "//", "~"))
            ):
                raise ValueError("Absolute target_slice paths are not permitted.")
            normalized = candidate.replace("\\", "/")
            segments = [part for part in normalized.split("/") if part]
            if any(part in {".", ".."} for part in segments):
                raise ValueError("target_slice path traversal is not permitted.")
            decoded = unquote(candidate)
            if decoded == candidate:
                break
            candidate = decoded
        else:
            raise ValueError("target_slice has excessive URL encoding.")
        final_windows_path = PureWindowsPath(candidate)
        if final_windows_path.is_absolute() or final_windows_path.drive:
            raise ValueError("Absolute target_slice paths are not permitted.")
        normalized_target = candidate.replace("\\", "/")
        final_segments = [part for part in normalized_target.split("/") if part]
        if (
            any(part in {".", ".."} for part in final_segments)
            or not final_segments
            or not _REPO_TARGET_RE.fullmatch(normalized_target)
        ):
            raise ValueError("target_slice contains unsupported path characters.")
        return "/".join(final_segments)

    @field_validator("goal")
    @classmethod
    def goal_trimmed(cls, value: str) -> str:
        return (value or "").strip()


class OwnerApprovalRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    confirm: StrictBool = False
    reason: str = Field(default="", max_length=2000)


class RedesignAPIState:
    """Per-app run metadata; the orchestrator remains the source of run state."""

    def __init__(self) -> None:
        self.lock = threading.RLock()
        self.requests: dict[str, RedesignStartRequest] = {}
        self.status_overrides: dict[str, str] = {}


_state_creation_lock = threading.Lock()


def _get_api_state(request: Request) -> RedesignAPIState:
    state = getattr(request.app.state, "redesign_api_state", None)
    if isinstance(state, RedesignAPIState):
        return state
    with _state_creation_lock:
        state = getattr(request.app.state, "redesign_api_state", None)
        if not isinstance(state, RedesignAPIState):
            state = RedesignAPIState()
            request.app.state.redesign_api_state = state
    return state


DEFAULT_REDESIGN_GOAL = (
    "Refine visual hierarchy, OKLCH design tokens, spacing, and WCAG 2.2 AA "
    "contrast while preserving all Props and Hook contracts."
)


def _default_live_task_builder(body: RedesignStartRequest) -> RedesignTaskSpec:
    goal = body.goal.strip() or DEFAULT_REDESIGN_GOAL
    return RedesignTaskSpec(
        domain_slice=body.target_slice,
        proposal=goal,
        design=goal,
        tasks=[goal],
    )


def get_redesign_orchestrator(request: Request) -> FrontendRedesignOrchestrator:
    orchestrator = getattr(request.app.state, "frontend_redesign_orchestrator", None)
    if orchestrator is not None and callable(getattr(orchestrator, "run", None)):
        return orchestrator
    # Default live adapter: real isolated-worktree execution, fail-closed
    # (503) whenever git/repo discovery is unavailable — never fabricated.
    try:
        from core.redesign.live_adapter import (
            LiveAdapterUnavailableError,
            LiveWorktreeRedesignAdapter,
        )

        adapter = LiveWorktreeRedesignAdapter()
    except LiveAdapterUnavailableError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Frontend redesign adapters are not configured.",
        ) from exc
    except Exception as exc:
        logger.exception("Live redesign adapter unavailable.")
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Frontend redesign adapters are not configured.",
        ) from exc
    request.app.state.frontend_redesign_orchestrator = adapter
    return adapter  # type: ignore[return-value]


def get_redesign_task_builder(request: Request) -> TaskBuilder:
    builder = getattr(request.app.state, "redesign_task_builder", None)
    if callable(builder):
        return builder
    return _default_live_task_builder


def _catalog_payload() -> dict[str, Any]:
    try:
        skills = SkillRegistry(catalog_dirs=[REDESIGN_SKILLS_DIR]).list_skills()
    except (OSError, ValueError) as exc:
        logger.exception("Could not load the frontend redesign skill catalog.")
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Frontend redesign skill catalog is unavailable.",
        ) from exc
    return {
        "design_md_present": (REPOSITORY_ROOT / "DESIGN.md").is_file(),
        "agents_md_present": (
            REPOSITORY_ROOT / "frontend" / "azark_frontend" / "AGENTS.md"
        ).is_file(),
        "skills": [
            {
                "name": skill.name,
                "phase": skill.phase,
                "conflict_group": skill.conflict_group,
            }
            for skill in skills
        ],
        "mcp_servers": list(REQUIRED_MCP_SERVERS),
        "max_active_skills": 3,
    }


def _run_status(run: RedesignRun, api_state: RedesignAPIState) -> str:
    with api_state.lock:
        override = api_state.status_overrides.get(run.run_id)
    if override is not None:
        return override
    if run.status is RedesignRunStatus.APPROVED:
        return "APPROVED_READY_FOR_MERGE"
    if run.status is RedesignRunStatus.ABORTED:
        return "ROLLED_BACK"
    return run.status.value


def _event_payload(event: Any) -> dict[str, Any]:
    dumped = event.model_dump(mode="json")
    event_type = dumped.get("type", "UNKNOWN")
    payload = dumped.get("payload", {})
    if event_type == "STEP_STARTED":
        stage_name = payload.get("stage", "")
        stage_number = _STAGE_NUMBERS.get(stage_name, 0)
        label = payload.get("detail", "")
    elif event_type == "TOOL_CALL_START":
        stage_number = 0
        label = payload.get("tool_name", "")
    elif event_type == "STATE_DELTA":
        stage_number = 0
        label = payload.get("state_path", "")
    else:
        stage_number = 8
        label = "Review ready"
    return {
        **dumped,
        "stage": stage_number,
        "label": label,
        "timestamp": dumped.get("timestamp", ""),
    }


def _serialize_run(
    run: RedesignRun,
    request_data: RedesignStartRequest,
    api_state: RedesignAPIState,
) -> dict[str, Any]:
    review = None
    if run.review_packet is not None:
        packet = run.review_packet
        preserved_value = run.discovery.get("props_contracts_preserved")
        review = {
            "worktree_branch": str(
                run.discovery.get("worktree_branch")
                or f"detached/{run.worktree_id or 'unknown'}"
            ),
            "worktree_id": run.worktree_id,
            "diff_hash": packet.raw_code_diff_sha256,
            "wcag_violations": packet.wcag_delta.after_violations,
            "props_contracts_preserved": (
                bool(preserved_value)
                if isinstance(preserved_value, bool)
                else bool(run.locked_props_sha256)
            ),
            "iterations_used": len(run.verification_results),
            "raw_tool_params": run.discovery.get("raw_tool_params") or {},
            "mode": str(
                run.discovery.get("mode")
                or ("dry_run" if request_data.dry_run else "live_edit")
            ),
            "model_used": run.discovery.get("model_used"),
            "changed_files": list(run.discovery.get("changed_files") or []),
            "diff_preview": str(run.discovery.get("diff_preview") or ""),
            "diff_stats": dict(
                run.discovery.get("diff_stats")
                or {"files": 0, "insertions": 0, "deletions": 0}
            ),
            "before_after_preview": {
                "before": packet.before_screenshot.asset_id,
                "after": packet.after_screenshot.asset_id,
                "before_image_url": run.discovery.get("before_image_url"),
                "after_image_url": run.discovery.get("after_image_url"),
                "capture_mode": str(
                    run.discovery.get("capture_mode") or "static_diff_only"
                ),
            },
            "can_rollback": bool(packet.atomic_rollback_handle),
        }
    stage_number = _STAGE_NUMBERS.get(run.stage.value, 0)
    return {
        "run_id": run.run_id,
        "target_slice": request_data.target_slice,
        "goal": request_data.goal,
        "dry_run": request_data.dry_run,
        "status": _run_status(run, api_state),
        "current_stage": stage_number,
        "events": [_event_payload(event) for event in run.events],
        "hitl_review": review,
        "preview_server": run.discovery.get("preview_server"),
        "apply_result": run.discovery.get("apply_result"),
        "model_profile": run.discovery.get("model_profile"),
        "failure_reason": run.failure_reason or None,
    }


async def _get_run_or_404(
    run_id: str,
    orchestrator: FrontendRedesignOrchestrator,
    api_state: RedesignAPIState,
) -> tuple[RedesignRun, RedesignStartRequest]:
    with api_state.lock:
        request_data = api_state.requests.get(run_id)
    if request_data is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Redesign run not found."
        )
    try:
        run = await asyncio.to_thread(orchestrator.get_run, run_id)
    except KeyError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Redesign run not found.",
        ) from exc
    return run, request_data


@router.get("/catalog")
async def get_redesign_catalog(
    _principal: AuthPrincipal = Depends(READ_AUTH),
) -> dict[str, Any]:
    return _catalog_payload()


@router.post("/runs", status_code=status.HTTP_201_CREATED)
async def start_redesign_run(
    body: RedesignStartRequest,
    request: Request,
    _principal: AuthPrincipal = Depends(OPERATOR_AUTH),
    orchestrator: FrontendRedesignOrchestrator = Depends(get_redesign_orchestrator),
    task_builder: TaskBuilder = Depends(get_redesign_task_builder),
) -> dict[str, Any]:
    if not body.dry_run and _principal.role < Role.ADMIN:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Non-dry-run redesigns require owner authorization.",
        )
    try:
        built = task_builder(body)
        if inspect.isawaitable(built):
            built = await built
        if not isinstance(built, RedesignTaskSpec):
            raise TypeError("Redesign task builder must return RedesignTaskSpec.")
        _run_params = inspect.signature(orchestrator.run).parameters
        run_kwargs: dict[str, Any] = {}
        if "dry_run" in _run_params:
            run_kwargs["dry_run"] = body.dry_run
        if "model_profile" in _run_params:
            run_kwargs["model_profile"] = body.model_profile
        run = await asyncio.to_thread(orchestrator.run, built, **run_kwargs)
    except HTTPException:
        raise
    except (ValueError, TypeError) as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)
        ) from exc
    except Exception as exc:
        logger.exception("Redesign run could not be started.")
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Frontend redesign run failed closed.",
        ) from exc
    api_state = _get_api_state(request)
    with api_state.lock:
        api_state.requests[run.run_id] = body
    return _serialize_run(run, body, api_state)


@router.get("/runs")
async def list_redesign_runs(
    request: Request,
    _principal: AuthPrincipal = Depends(READ_AUTH),
    orchestrator: FrontendRedesignOrchestrator = Depends(get_redesign_orchestrator),
) -> dict[str, Any]:
    api_state = _get_api_state(request)
    with api_state.lock:
        records = list(api_state.requests.items())
    runs: list[dict[str, Any]] = []
    for run_id, request_data in records:
        try:
            run = await asyncio.to_thread(orchestrator.get_run, run_id)
        except KeyError as exc:
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="Redesign run registry is inconsistent.",
            ) from exc
        runs.append(_serialize_run(run, request_data, api_state))
    runs.sort(key=lambda item: item["run_id"])
    return {"count": len(runs), "runs": runs}


@router.get("/runs/{run_id}")
async def get_redesign_run(
    run_id: str,
    request: Request,
    _principal: AuthPrincipal = Depends(READ_AUTH),
    orchestrator: FrontendRedesignOrchestrator = Depends(get_redesign_orchestrator),
) -> dict[str, Any]:
    api_state = _get_api_state(request)
    run, request_data = await _get_run_or_404(run_id, orchestrator, api_state)
    return _serialize_run(run, request_data, api_state)


@router.get("/runs/{run_id}/events")
async def stream_redesign_events(
    run_id: str,
    request: Request,
    _principal: AuthPrincipal = Depends(READ_AUTH),
    orchestrator: FrontendRedesignOrchestrator = Depends(get_redesign_orchestrator),
) -> StreamingResponse:
    api_state = _get_api_state(request)
    await _get_run_or_404(run_id, orchestrator, api_state)
    events = await asyncio.to_thread(lambda: list(orchestrator.stream_events(run_id)))

    async def event_stream() -> AsyncIterator[str]:
        for event in events:
            payload = event.model_dump(mode="json")
            yield (
                "data: "
                + json.dumps(payload, separators=(",", ":"), ensure_ascii=False)
                + "\n\n"
            )

    return StreamingResponse(
        event_stream(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@router.post("/runs/{run_id}/approve")
async def approve_redesign_run(
    run_id: str,
    request: Request,
    body: OwnerApprovalRequest,
    principal: AuthPrincipal = Depends(OWNER_AUTH),
    orchestrator: FrontendRedesignOrchestrator = Depends(get_redesign_orchestrator),
) -> dict[str, Any]:
    if body.confirm is not True or not body.reason.strip():
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Explicit confirmation and a non-empty owner reason are required.",
        )
    api_state = _get_api_state(request)
    _run, request_data = await _get_run_or_404(run_id, orchestrator, api_state)
    try:
        updated = await asyncio.to_thread(
            orchestrator.approve,
            run_id,
            owner_id=principal.actor,
        )
    except KeyError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Redesign run not found."
        ) from exc
    except PermissionError as exc:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN, detail=str(exc)
        ) from exc
    except RuntimeError as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT, detail=str(exc)
        ) from exc
    with api_state.lock:
        api_state.status_overrides[run_id] = "APPROVED_READY_FOR_MERGE"
    return _serialize_run(updated, request_data, api_state)


@router.post("/runs/{run_id}/rollback")
async def rollback_redesign_run(
    run_id: str,
    request: Request,
    principal: AuthPrincipal = Depends(OWNER_AUTH),
    orchestrator: FrontendRedesignOrchestrator = Depends(get_redesign_orchestrator),
) -> dict[str, Any]:
    api_state = _get_api_state(request)
    run, request_data = await _get_run_or_404(run_id, orchestrator, api_state)
    try:
        if run.status is RedesignRunStatus.PENDING_OWNER_APPROVAL:
            updated = await asyncio.to_thread(
                orchestrator.reject_and_rollback,
                run_id,
                owner_id=principal.actor,
            )
        else:
            updated = await asyncio.to_thread(
                orchestrator.abort_and_rollback,
                run_id,
                owner_id=principal.actor,
            )
    except KeyError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Redesign run not found."
        ) from exc
    except PermissionError as exc:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN, detail=str(exc)
        ) from exc
    except RuntimeError as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT, detail=str(exc)
        ) from exc
    with api_state.lock:
        api_state.status_overrides[run_id] = "ROLLED_BACK"
    return _serialize_run(updated, request_data, api_state)


@router.post("/runs/{run_id}/preview-start")
async def start_redesign_preview(
    run_id: str,
    request: Request,
    body: OwnerApprovalRequest,
    principal: AuthPrincipal = Depends(OWNER_AUTH),
    orchestrator: FrontendRedesignOrchestrator = Depends(get_redesign_orchestrator),
) -> dict[str, Any]:
    if body.confirm is not True or not body.reason.strip():
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Explicit confirmation and a non-empty owner reason are required.",
        )
    api_state = _get_api_state(request)
    _run, request_data = await _get_run_or_404(run_id, orchestrator, api_state)
    try:
        updated = await asyncio.to_thread(orchestrator.start_preview, run_id)
    except KeyError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Redesign run not found."
        ) from exc
    except PermissionError as exc:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN, detail=str(exc)
        ) from exc
    except RuntimeError as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT, detail=str(exc)
        ) from exc
    with api_state.lock:
        api_state.status_overrides[run_id] = _run_status(updated, api_state)
    return _serialize_run(updated, request_data, api_state)


@router.post("/runs/{run_id}/preview-stop")
async def stop_redesign_preview(
    run_id: str,
    request: Request,
    body: OwnerApprovalRequest,
    principal: AuthPrincipal = Depends(OWNER_AUTH),
    orchestrator: FrontendRedesignOrchestrator = Depends(get_redesign_orchestrator),
) -> dict[str, Any]:
    if body.confirm is not True or not body.reason.strip():
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Explicit confirmation and a non-empty owner reason are required.",
        )
    api_state = _get_api_state(request)
    _run, request_data = await _get_run_or_404(run_id, orchestrator, api_state)
    try:
        updated = await asyncio.to_thread(orchestrator.stop_preview, run_id)
    except KeyError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Redesign run not found."
        ) from exc
    except RuntimeError as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT, detail=str(exc)
        ) from exc
    with api_state.lock:
        api_state.status_overrides[run_id] = _run_status(updated, api_state)
    return _serialize_run(updated, request_data, api_state)


@router.post("/runs/{run_id}/apply")
async def apply_redesign_run(
    run_id: str,
    request: Request,
    body: OwnerApprovalRequest,
    principal: AuthPrincipal = Depends(OWNER_AUTH),
    orchestrator: FrontendRedesignOrchestrator = Depends(get_redesign_orchestrator),
) -> dict[str, Any]:
    if body.confirm is not True or not body.reason.strip():
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Explicit confirmation and a non-empty owner reason are required.",
        )
    api_state = _get_api_state(request)
    _run, request_data = await _get_run_or_404(run_id, orchestrator, api_state)
    try:
        updated = await asyncio.to_thread(
            orchestrator.apply_approved_run,
            run_id,
            owner_id=principal.actor,
            reason=body.reason,
        )
    except KeyError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Redesign run not found."
        ) from exc
    except PermissionError as exc:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN, detail=str(exc)
        ) from exc
    except RuntimeError as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT, detail=str(exc)
        ) from exc
    apply_result = updated.discovery.get("apply_result") or {}
    if updated.status is not RedesignRunStatus.APPROVED or not apply_result.get(
        "applied"
    ):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=str(apply_result.get("detail") or "Apply failed."),
        )
    with api_state.lock:
        api_state.status_overrides[run_id] = "APPLIED"
    return _serialize_run(updated, request_data, api_state)


__all__ = [
    "OwnerApprovalRequest",
    "RedesignAPIState",
    "RedesignStartRequest",
    "get_redesign_orchestrator",
    "get_redesign_task_builder",
    "router",
]
