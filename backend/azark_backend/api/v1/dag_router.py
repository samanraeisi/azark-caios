"""
AZARK OS - Directed Acyclic Graph (DAG) Telemetry Router.
Exposes live multi-agent execution DAG snapshots and real persisted missions
from RoadMapOperator's PostgreSQL Task Journal without synthetic/mock plans.
"""

from __future__ import annotations

import logging
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Depends, Query, Request

from core.operator.dag_dispatcher import get_latest_dag_snapshot
from core.security.api_auth import AuthPrincipal, Role, require_role

logger = logging.getLogger("AZARK.API.DAG")
router = APIRouter(prefix="/api/v1/dag", tags=["Task Graph (DAG)"])


def _resolve_operator_journal(request: Request) -> Any:
    """Resolve the mounted OperatorTaskJournal from app state or NexusGateway."""
    app_state = getattr(request.app, "state", None)
    nexus = getattr(app_state, "nexus", None) if app_state is not None else None
    for holder in (nexus, app_state):
        if holder is None:
            continue
        op = getattr(holder, "operator", None)
        if op is not None and getattr(op, "journal", None) is not None:
            return op.journal
        for attr in ("task_journal", "operator_journal", "journal"):
            candidate = getattr(holder, attr, None)
            if candidate is not None and hasattr(candidate, "list_tasks"):
                return candidate
    return None


def _map_step_status(task_state_str: str, step_idx: int, total_steps: int, has_output: bool) -> str:
    """Maps an OperatorTaskState to a truthful DAG node status."""
    st = task_state_str.upper()
    if st == "COMPLETED":
        return "COMPLETED"
    if st in {"FAILED", "INTERRUPTED", "CANCELLED"}:
        if has_output:
            return "COMPLETED"
        return "FAILED" if step_idx == total_steps - 1 else "PENDING"
    if st == "PAUSED_FOR_APPROVAL":
        return "COMPLETED" if has_output else "WAITING_APPROVAL"
    if st in {"OBSERVING", "UNDERSTANDING", "DIAGNOSING", "VERIFYING"}:
        return "COMPLETED" if has_output else "EXECUTING"
    return "PENDING"


def _task_record_to_dag_plan(record: Any) -> Dict[str, Any]:
    """Converts a real persisted OperatorTaskRecord into a DAG plan structure."""
    task_id = str(getattr(record, "task_id", "unknown-task"))
    instruction = str(getattr(record, "instruction", "") or "Operator Mission")
    raw_state = getattr(record, "state", "RECEIVED")
    state_str = raw_state.value if hasattr(raw_state, "value") else str(raw_state)
    created_at = getattr(record, "created_at", None)
    created_iso = created_at.isoformat() if hasattr(created_at, "isoformat") else str(created_at or datetime.now(timezone.utc).isoformat())

    validated_plan = getattr(record, "validated_plan", None)
    approved_steps = list(getattr(validated_plan, "approved_steps", []) or []) if validated_plan is not None else []
    tool_outputs = getattr(record, "tool_outputs", None) or {}

    steps: List[Dict[str, Any]] = [
        {
            "id": f"{task_id}-intake",
            "name": "RoadMapOperator Intake",
            "action": "intent_and_skill_routing",
            "dependencies": [],
            "status": "COMPLETED" if state_str != "RECEIVED" else "EXECUTING",
        }
    ]

    prev_id = steps[0]["id"]
    if approved_steps:
        for idx, step in enumerate(approved_steps):
            step_id = str(getattr(step, "step_id", f"step-{idx + 1}"))
            tool_name = str(getattr(step, "tool_name", "tool_step"))
            risk_level = str(getattr(step, "risk_level", "LOW"))
            needs_approval = bool(getattr(step, "requires_human_approval", False))
            has_out = step_id in tool_outputs or tool_name in tool_outputs
            steps.append(
                {
                    "id": step_id,
                    "name": tool_name,
                    "action": f"{risk_level} · {'policy_gate' if needs_approval else 'bounded_exec'}",
                    "dependencies": [prev_id],
                    "status": _map_step_status(state_str, idx, len(approved_steps), has_out),
                }
            )
            prev_id = step_id
    else:
        steps.append(
            {
                "id": f"{task_id}-reasoning",
                "name": "RAHC Cognitive Synthesis",
                "action": state_str.lower(),
                "dependencies": [prev_id],
                "status": "COMPLETED" if state_str == "COMPLETED" else ("FAILED" if state_str in {"FAILED", "INTERRUPTED", "CANCELLED"} else "EXECUTING"),
            }
        )
        prev_id = steps[-1]["id"]

    verifier_status = (
        "COMPLETED"
        if state_str == "COMPLETED"
        else ("FAILED" if state_str in {"FAILED", "INTERRUPTED"} else ("EXECUTING" if state_str == "VERIFYING" else "PENDING"))
    )
    steps.append(
        {
            "id": f"{task_id}-verify",
            "name": "Independent Verifier",
            "action": "evidence_verification",
            "dependencies": [prev_id],
            "status": verifier_status,
        }
    )

    plan_status = "completed" if state_str == "COMPLETED" else ("failed" if state_str in {"FAILED", "INTERRUPTED"} else "approved")
    return {
        "plan_id": task_id,
        "version": 1,
        "goal": instruction[:160],
        "status": plan_status,
        "created_at": created_iso,
        "steps": steps,
    }


@router.get("/active")
async def get_active_dag_plan(
    request: Request,
    task_id: Optional[str] = Query(default=None, description="Optional persisted task_id to inspect as DAG"),
    _principal: AuthPrincipal = Depends(require_role(Role.READ)),
) -> Dict[str, Any]:
    """Returns the latest live DAG snapshot or a real persisted Operator mission DAG (zero mock plans)."""
    journal = _resolve_operator_journal(request)
    recent_tasks: List[Dict[str, Any]] = []
    persisted_records: List[Any] = []

    if journal is not None:
        try:
            persisted_records = await journal.list_tasks(limit=12)
            for rec in persisted_records:
                raw_st = getattr(rec, "state", "RECEIVED")
                st_str = raw_st.value if hasattr(raw_st, "value") else str(raw_st)
                updated = getattr(rec, "updated_at", None) or getattr(rec, "created_at", None)
                recent_tasks.append(
                    {
                        "task_id": str(getattr(rec, "task_id", "")),
                        "instruction": str(getattr(rec, "instruction", ""))[:100],
                        "state": st_str,
                        "updated_at": updated.isoformat() if hasattr(updated, "isoformat") else str(updated or ""),
                    }
                )
        except Exception as exc:
            logger.debug("OperatorTaskJournal lookup skipped in DAG router: %s", exc)

    if task_id:
        for rec in persisted_records:
            if str(getattr(rec, "task_id", "")) == task_id:
                return {
                    "status": "success",
                    "source": "persisted_operator_journal",
                    "active_plan": _task_record_to_dag_plan(rec),
                    "recent_tasks": recent_tasks,
                }

    live_snapshot = get_latest_dag_snapshot()
    if live_snapshot is not None:
        return {
            "status": "success",
            "source": "live_operator_dag",
            "active_plan": live_snapshot.model_dump(mode="json"),
            "recent_tasks": recent_tasks,
        }

    if persisted_records:
        return {
            "status": "success",
            "source": "persisted_operator_journal",
            "active_plan": _task_record_to_dag_plan(persisted_records[0]),
            "recent_tasks": recent_tasks,
        }

    return {
        "status": "success",
        "source": "idle_no_active_mission",
        "active_plan": {
            "plan_id": "idle",
            "version": 1,
            "goal": "No active or persisted mission recorded yet.",
            "status": "idle",
            "created_at": datetime.now(timezone.utc).isoformat(),
            "steps": [],
        },
        "recent_tasks": [],
    }
