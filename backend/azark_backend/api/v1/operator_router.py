"""
Enterprise REST API endpoints for RoadMap Operator Lite & Boost (AZK-R8 / AZK-R9).
Exposes task submission, status inspection, approval resumption, safe cancellation,
and explicit owner-triggered Operator Boost (27B) escalation for the AZARK OS Dashboard.
"""

from __future__ import annotations

import os
from typing import Any, Dict, Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from core.security.api_auth import AuthPrincipal, Role, require_role
from pydantic import BaseModel, Field

from core.operator.models import CanonicalTaskLifecycle, OPERATOR_TO_CANONICAL_LIFECYCLE, OperatorTaskState
from core.operator.fast_path import get_fast_path_summary

from core.operator.proactive_observer import (
    ScenarioFeedbackRequest,
    get_default_proactive_observer,
)

router = APIRouter(tags=["RoadMap Operator MVP & Boost"])

class SubmitOperatorTaskRequest(BaseModel):
    instruction: str = Field(..., min_length=1, max_length=8000)
    session_id: str = Field(default="operator-lite-session", max_length=255)
    require_verification: bool = Field(default=True)


class CancelOperatorTaskRequest(BaseModel):
    reason: str = Field(default="Cancelled by operator", max_length=500)


def _get_operator(request: Request):
    nexus = getattr(request.app.state, "nexus", None)
    operator = getattr(nexus, "operator", None) if nexus is not None else None
    if operator is None:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="RoadMapOperator runtime is not initialized.",
        )
    return operator


# Deterministic English Quick Commands catalog (read-only metadata).
# Every server_id below is a live MCP server: declarative servers are
# registered from core/mcp/mcp_servers.json; codebase_memory_ro is the
# built-in read-only registration in core/mcp/code_intelligence_mcp.py.
# Prompts reference only allowlisted behaviour — never excluded tools
# (destructive, config-tampering, process-killing, or credential tools).
_QUICK_COMMAND_CATEGORIES = [
    {
        "category": "Code Intelligence",
        "mode": "read_only",
        "server_ids": ["serena_ro", "codebase_memory_ro", "context7_ro"],
    },
    {
        "category": "Git & Repo Ops",
        "mode": "policy_gate",
        "server_ids": ["git_rw"],
    },
    {
        "category": "Tri-Hybrid Memory",
        "mode": "policy_gate",
        "server_ids": ["postgres_rw", "qdrant_rw", "neo4j_rw"],
    },
    {
        "category": "Workflow Automation",
        "mode": "read_only / policy_gate",
        "server_ids": ["automation_ro", "automation_rw"],
    },
    {
        "category": "Headless Browser & Guarded System",
        "mode": "read_only / policy_gate",
        "server_ids": ["playwright_ro", "desktop_commander_rw"],
    },
]

_QUICK_COMMANDS = [
    {
        "id": "ci-symbol-references",
        "category": "Code Intelligence",
        "title": "Find symbol references",
        "prompt": "Find the definition and all references of the symbol 'RoadMapOperator' in this repository; report file paths and line numbers only.",
        "server_id": "serena_ro",
        "mode": "read_only",
        "requires_approval": False,
    },
    {
        "id": "ci-call-graph",
        "category": "Code Intelligence",
        "title": "Map callers and dependencies",
        "prompt": "List the callers and callees of 'RoadMapOperator' and summarize the dependency path before any refactor.",
        "server_id": "codebase_memory_ro",
        "mode": "read_only",
        "requires_approval": False,
    },
    {
        "id": "ci-library-docs",
        "category": "Code Intelligence",
        "title": "Check library documentation",
        "prompt": "Resolve the library id for 'fastapi' and query its current documentation for 'streamable http MCP server'.",
        "server_id": "context7_ro",
        "mode": "read_only",
        "requires_approval": False,
    },
    {
        "id": "git-status",
        "category": "Git & Repo Ops",
        "title": "Inspect repository status",
        "prompt": "Run git status, git diff, and git log -5 in this repository and summarize the changed files.",
        "server_id": "git_rw",
        "mode": "policy_gate",
        "requires_approval": True,
    },
    {
        "id": "git-branches",
        "category": "Git & Repo Ops",
        "title": "Review branches",
        "prompt": "List local branches with git branch and show the five most recent commits on the current branch.",
        "server_id": "git_rw",
        "mode": "policy_gate",
        "requires_approval": True,
    },
    {
        "id": "memory-postgres-tasks",
        "category": "Tri-Hybrid Memory",
        "title": "Query recent operator tasks",
        "prompt": "Query the operator task journal for the 10 most recent tasks and report task_id, state, and created_at.",
        "server_id": "postgres_rw",
        "mode": "policy_gate",
        "requires_approval": True,
    },
    {
        "id": "memory-qdrant-search",
        "category": "Tri-Hybrid Memory",
        "title": "Search vector memory",
        "prompt": "Search the azark_mcp_memory collection for 'PolicyGate approval' and list the closest matching memories.",
        "server_id": "qdrant_rw",
        "mode": "policy_gate",
        "requires_approval": True,
    },
    {
        "id": "memory-neo4j-schema",
        "category": "Tri-Hybrid Memory",
        "title": "Inspect graph schema",
        "prompt": "Show the Neo4j node labels and relationship types, then count Task nodes with a read-only Cypher query.",
        "server_id": "neo4j_rw",
        "mode": "policy_gate",
        "requires_approval": True,
    },
    {
        "id": "automation-list-workflows",
        "category": "Workflow Automation",
        "title": "List and validate workflows",
        "prompt": "List automation workflows, run a health check, and validate the 'nightly-report' workflow graph read-only.",
        "server_id": "automation_ro",
        "mode": "read_only",
        "requires_approval": False,
    },
    {
        "id": "automation-create-workflow",
        "category": "Workflow Automation",
        "title": "Create a workflow",
        "prompt": "Create a new automation workflow named 'nightly-report' with one schedule trigger node; stop for PolicyGate approval before saving.",
        "server_id": "automation_rw",
        "mode": "policy_gate",
        "requires_approval": True,
    },
    {
        "id": "browser-snapshot",
        "category": "Headless Browser & Guarded System",
        "title": "Snapshot a page headlessly",
        "prompt": "Open https://example.com headlessly, take a browser snapshot, and list console messages and network requests.",
        "server_id": "playwright_ro",
        "mode": "read_only",
        "requires_approval": False,
    },
    {
        "id": "desktop-list-directory",
        "category": "Headless Browser & Guarded System",
        "title": "List a directory",
        "prompt": "List the directory '/workspace/azark-caios' and report entries with their sizes; stop for PolicyGate approval before executing.",
        "server_id": "desktop_commander_rw",
        "mode": "policy_gate",
        "requires_approval": True,
    },
]


@router.get("/api/v1/operator/quick-commands")
@router.get("/api/nexus/operator/quick-commands")
async def list_operator_quick_commands(
    _principal: AuthPrincipal = Depends(require_role(Role.READ)),
) -> Dict[str, Any]:
    """Returns the deterministic English Quick Commands catalog.

    Read-only metadata only: executing a command still goes through the
    Operator pipeline, where `policy_gate` servers require a single-use
    PolicyGate approval grant (`requires_approval` mirroring `read_only`).
    """
    return {
        "status": "ok",
        "language": "en",
        "categories": [dict(category) for category in _QUICK_COMMAND_CATEGORIES],
        "commands": [dict(command) for command in _QUICK_COMMANDS],
        "total": len(_QUICK_COMMANDS),
    }


@router.get("/api/v1/operator/fast-path")
@router.get("/api/nexus/operator/fast-path")
async def get_operator_fast_path_summary(
    _principal: AuthPrincipal = Depends(require_role(Role.READ)),
) -> Dict[str, Any]:
    """Returns the read-only deterministic Operator Fast-Path summary."""
    return {
        "status": "ok",
        "fast_path": get_fast_path_summary(),
    }


@router.get("/api/v1/operator/boost/status")
@router.get("/api/nexus/operator/boost/status")
async def get_operator_boost_status(
    request: Request,
    _principal: AuthPrincipal = Depends(require_role(Role.READ)),
) -> Dict[str, Any]:
    """Returns hardware readiness, GPU lease state, and AirLLM health for Operator Boost (27B)."""
    operator = _get_operator(request)
    status_payload = await operator.boost_coordinator.get_status()
    return {
        "status": "ok",
        "boost": status_payload,
    }


@router.post("/api/v1/operator/tasks")
@router.post("/api/nexus/operator/tasks")
async def submit_operator_task(
    payload: SubmitOperatorTaskRequest,
    request: Request,
    _principal: AuthPrincipal = Depends(require_role(Role.OPERATOR)),
) -> Dict[str, Any]:
    """Submits a task to RoadMapOperator Lite MVP and executes until completion or approval pause."""
    operator = _get_operator(request)
    try:
        record = await operator.submit_task(
            instruction=payload.instruction,
            session_id=payload.session_id,
            require_verification=payload.require_verification,
        )
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc))

    response = {
        "status": "ok",
        "task": record.model_dump(mode="json"),
    }
    execution_output = getattr(record, "step_execution_output", None) or {}
    if isinstance(execution_output, dict) and execution_output.get("fast_path") is True:
        response["metadata"] = {
            "fast_path": True,
            "latency_ms": execution_output.get("latency_ms"),
        }
    return response


@router.get("/api/v1/operator/tasks")
@router.get("/api/nexus/operator/tasks")
async def list_operator_tasks(
    request: Request,
    limit: int = Query(25, ge=1, le=200),
    offset: int = Query(0, ge=0),
    state: Optional[str] = Query(None, description="Filter by OperatorTaskState"),
    _principal: AuthPrincipal = Depends(require_role(Role.READ)),
) -> Dict[str, Any]:
    """Lists durable Operator tasks from PostgreSQL or in-memory journal."""
    operator = _get_operator(request)
    normalized_state: Optional[str] = None
    canonical_filter: Optional[str] = None
    if state:
        raw_clean = state.strip()
        upper_clean = raw_clean.upper()
        lower_clean = raw_clean.lower()
        valid_internal = {s.value for s in OperatorTaskState}
        valid_canonical = {c.value for c in CanonicalTaskLifecycle}
        if upper_clean in valid_internal:
            normalized_state = upper_clean
        elif lower_clean in valid_canonical:
            canonical_filter = lower_clean
        else:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=(
                    f"Invalid state '{state}'. Valid options: "
                    f"{sorted(valid_internal | valid_canonical)}"
                ),
            )

    if canonical_filter is not None:
        all_records = await operator.journal.list_tasks(limit=200, offset=0, state=None)
        matched = [
            r
            for r in all_records
            if OPERATOR_TO_CANONICAL_LIFECYCLE.get(r.state) == CanonicalTaskLifecycle(canonical_filter)
        ]
        records = matched[offset : offset + limit]
    else:
        records = await operator.journal.list_tasks(
            limit=limit,
            offset=offset,
            state=normalized_state,
        )
    return {
        "count": len(records),
        "limit": limit,
        "offset": offset,
        "tasks": [r.to_summary_dict() for r in records],
    }


@router.get("/api/v1/operator/tasks/{task_id}")
@router.get("/api/nexus/operator/tasks/{task_id}")
async def get_operator_task(
    task_id: str,
    request: Request,
    _principal: AuthPrincipal = Depends(require_role(Role.READ)),
) -> Dict[str, Any]:
    """Retrieves full lifecycle details, observations, plan, and verification report for a task."""
    operator = _get_operator(request)
    record = await operator.journal.get_task(task_id)
    if record is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Operator task '{task_id}' not found.",
        )
    return {
        "status": "ok",
        "task": record.model_dump(mode="json"),
    }


@router.post("/api/v1/operator/tasks/{task_id}/boost")
@router.post("/api/nexus/operator/tasks/{task_id}/boost")
async def escalate_task_to_boost(
    task_id: str,
    request: Request,
    _principal: AuthPrincipal = Depends(require_role(Role.OPERATOR)),
) -> Dict[str, Any]:
    """
    Explicit owner-triggered escalation to Operator Boost (Qwen3.8-27B via AirLLM).
    Acquires an exclusive GPU lease and enforces PolicyGate validation on all proposed actions.
    """
    operator = _get_operator(request)
    try:
        record = await operator.escalate_to_boost(task_id)
    except KeyError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc))
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc))

    return {
        "status": "ok",
        "task": record.model_dump(mode="json"),
    }


@router.post("/api/v1/operator/tasks/{task_id}/resume")
@router.post("/api/nexus/operator/tasks/{task_id}/resume")
async def resume_operator_task(
    task_id: str,
    request: Request,
    _principal: AuthPrincipal = Depends(require_role(Role.OPERATOR)),
) -> Dict[str, Any]:
    """Resumes a PAUSED_FOR_APPROVAL task after PolicyGate approval decision."""
    operator = _get_operator(request)
    try:
        record = await operator.resume_task(task_id)
    except KeyError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc))
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc))

    return {
        "status": "ok",
        "task": record.model_dump(mode="json"),
    }


@router.post("/api/v1/operator/tasks/{task_id}/cancel")
@router.post("/api/nexus/operator/tasks/{task_id}/cancel")
async def cancel_operator_task(
    task_id: str,
    request: Request,
    payload: Optional[CancelOperatorTaskRequest] = None,
    _principal: AuthPrincipal = Depends(require_role(Role.OPERATOR)),
) -> Dict[str, Any]:
    """Cancels an active or paused Operator task and revokes any unused approval grant."""
    operator = _get_operator(request)
    reason = payload.reason if payload else "Cancelled by operator"
    try:
        record = await operator.cancel_task(task_id, reason=reason)
    except KeyError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc))

    return {
        "status": "ok",
        "task": record.model_dump(mode="json"),
    }




@router.post("/api/v1/operator/tasks/{task_id}/retry")
@router.post("/api/nexus/operator/tasks/{task_id}/retry")
async def retry_operator_task(
    task_id: str,
    request: Request,
    _principal: AuthPrincipal = Depends(require_role(Role.OPERATOR)),
) -> Dict[str, Any]:
    """Safely retries a terminal Operator task as a new task record without reusing prior grants."""
    operator = _get_operator(request)
    try:
        record = await operator.retry_task(task_id)
    except KeyError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc))
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc))

    payload = record.model_dump(mode="json")
    payload["lifecycle_stage"] = record.lifecycle_stage
    return {
        "status": "ok",
        "task": payload,
    }


@router.get("/api/v1/operator/scenarios")
@router.get("/api/nexus/operator/scenarios")
async def get_proactive_scenarios(
    request: Request,
    limit: int = Query(default=4, ge=1, le=8),
    exclude: Optional[str] = Query(default=None, max_length=600),
    use_system_one: bool = Query(default=False),
    _principal: AuthPrincipal = Depends(require_role(Role.READ)),
) -> Dict[str, Any]:
    """
    Returns the next rotating cycle of grounded proactive scenarios from the
    read-only Coco Observer + ATLAS Reflex ranker (zero mock data).
    """
    observer = (
        getattr(request.app.state, "proactive_observer", None)
        or get_default_proactive_observer()
    )
    policy_gate = None
    journal = None
    try:
        operator = _get_operator(request)
        policy_gate = getattr(operator, "policy_gate", None)
        journal = getattr(operator, "journal", None)
    except Exception:
        pass

    exclude_ids = [s.strip() for s in (exclude or "").split(",") if s.strip()]
    cycle = await observer.get_next_cycle(
        limit=limit,
        exclude_ids=exclude_ids,
        use_system_one=use_system_one,
        policy_gate=policy_gate,
        journal=journal,
    )
    return cycle.model_dump(mode="json")


@router.post("/api/v1/operator/scenarios/feedback")
@router.post("/api/nexus/operator/scenarios/feedback")
async def submit_proactive_scenario_feedback(
    payload: ScenarioFeedbackRequest,
    request: Request,
    _principal: AuthPrincipal = Depends(require_role(Role.OPERATOR)),
) -> Dict[str, Any]:
    """
    Records real user accept/dismiss feedback into the ATLAS Reflex CSV dataset
    so subsequent scenario cycles personalize without fabricated labels.
    """
    observer = (
        getattr(request.app.state, "proactive_observer", None)
        or get_default_proactive_observer()
    )
    return observer.record_feedback(payload)
