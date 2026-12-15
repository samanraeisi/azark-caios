"""
AZARK OS — Autonomous Sandbox Control Plane Router (/api/v1/autonomous).
Exposes REST lifecycle controls and sequenced WebSocket event streaming shared
by the Next.js Autonomous Lab dashboard and azark-shell CLI.
"""

from __future__ import annotations

import asyncio
import json
import logging
from pathlib import Path
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Request, WebSocket, WebSocketDisconnect, status

from core.operator.autonomous_manager import (
    ApproveGateRequest,
    AutonomousRunManager,
    PauseRunRequest,
    ResumeRunRequest,
    RollbackRunRequest,
    StartAutonomousRunRequest,
    StopRunRequest,
    get_autonomous_manager,
)
from pydantic import BaseModel, Field

from core.operator.mission_runner import MissionSpec
from core.operator.mission_worker import MissionWorker, get_default_mission_worker
from core.security.api_auth import AuthPrincipal, Role, require_role
from core.security.execution_context import TrustedExecutionRegistry
from core.security.founder_gate import (
    FounderGate,
    founder_action_fingerprint,
    is_founder_protected_path,
    manifest_hash,
)

logger = logging.getLogger("AZARK.API.AutonomousRouter")

router = APIRouter(prefix="/api/v1/autonomous", tags=["Autonomous Sandbox"])

READ_AUTH = require_role(Role.READ)
WRITE_AUTH = require_role(Role.OPERATOR)


@router.post("/runs", status_code=status.HTTP_201_CREATED)
async def start_autonomous_run(
    req: StartAutonomousRunRequest,
    request: Request,
    _principal: AuthPrincipal = Depends(WRITE_AUTH),
    manager: AutonomousRunManager = Depends(get_autonomous_manager),
) -> Dict[str, Any]:
    try:
        nexus = getattr(request.app.state, "nexus", None)
        memory_manager = getattr(nexus, "memory_manager", None) if nexus else None
        episodic_memory = getattr(memory_manager, "episodic", None)
        if episodic_memory is not None:
            manager.set_episodic_memory(episodic_memory)
        snapshot = await manager.start_run(req)
        return {"status": "ok", "run": snapshot.model_dump()}
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc))
    except RuntimeError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc))


@router.get("/runs")
async def list_autonomous_runs(
    status_filter: Optional[str] = Query(default=None, alias="status"),
    limit: int = Query(default=20, ge=1, le=100),
    _principal: AuthPrincipal = Depends(READ_AUTH),
    manager: AutonomousRunManager = Depends(get_autonomous_manager),
) -> Dict[str, Any]:
    statuses = [s.strip() for s in status_filter.split(",") if s.strip()] if status_filter else None
    runs = manager.list_runs(status_filter=statuses, limit=limit)
    return {"status": "ok", "count": len(runs), "runs": [r.model_dump() for r in runs]}


@router.get("/runs/{run_id}")
async def get_autonomous_run(
    run_id: str,
    after_seq: int = Query(default=0, ge=0),
    _principal: AuthPrincipal = Depends(READ_AUTH),
    manager: AutonomousRunManager = Depends(get_autonomous_manager),
) -> Dict[str, Any]:
    try:
        snapshot = manager.get_run(run_id)
        events = manager.get_events_after(run_id, after_seq=after_seq)
        return {
            "status": "ok",
            "run": snapshot.model_dump(),
            "events": [e.model_dump() for e in events],
        }
    except KeyError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc))


@router.post("/runs/{run_id}/pause")
async def pause_autonomous_run(
    run_id: str,
    req: PauseRunRequest = PauseRunRequest(),
    _principal: AuthPrincipal = Depends(WRITE_AUTH),
    manager: AutonomousRunManager = Depends(get_autonomous_manager),
) -> Dict[str, Any]:
    try:
        snapshot = await manager.pause_run(run_id, reason=req.reason)
        return {"status": "ok", "run": snapshot.model_dump()}
    except KeyError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc))


@router.post("/runs/{run_id}/resume")
async def resume_autonomous_run(
    run_id: str,
    req: ResumeRunRequest = ResumeRunRequest(),
    _principal: AuthPrincipal = Depends(WRITE_AUTH),
    manager: AutonomousRunManager = Depends(get_autonomous_manager),
) -> Dict[str, Any]:
    try:
        snapshot = await manager.resume_run(run_id, extend_minutes=req.extend_minutes)
        return {"status": "ok", "run": snapshot.model_dump()}
    except KeyError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc))


@router.post("/runs/{run_id}/stop")
async def stop_autonomous_run(
    run_id: str,
    req: StopRunRequest = StopRunRequest(),
    _principal: AuthPrincipal = Depends(WRITE_AUTH),
    manager: AutonomousRunManager = Depends(get_autonomous_manager),
) -> Dict[str, Any]:
    try:
        snapshot = await manager.stop_run(run_id, cleanup_worktree=req.cleanup_worktree)
        return {"status": "ok", "run": snapshot.model_dump()}
    except KeyError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc))


@router.post("/runs/{run_id}/rollback")
async def rollback_autonomous_run(
    run_id: str,
    req: RollbackRunRequest,
    request: Request,
    principal: AuthPrincipal = Depends(WRITE_AUTH),
    manager: AutonomousRunManager = Depends(get_autonomous_manager),
) -> Dict[str, Any]:
    try:
        rollback_manifest = manager.get_rollback_manifest(
            run_id,
            target_commit=req.target_commit,
        )
        protected_paths = [
            path
            for path in rollback_manifest["files"]
            if is_founder_protected_path(path)
        ]
        if protected_paths:
            target_scope = (
                f"{run_id}:{rollback_manifest['branch']}:"
                f"{rollback_manifest['from_commit']}:{rollback_manifest['to_commit']}"
            )
            approval_args = {
                "rollback_manifest": rollback_manifest,
                "protected_paths": protected_paths,
                "actor": principal.actor,
                "role": principal.role.name,
                "reason": req.reason,
            }
            action_fingerprint = founder_action_fingerprint(
                "core_rollback",
                target_scope,
                approval_args,
            )
            configured_gate = getattr(request.app.state, "policy_gate", None)
            if configured_gate is None:
                nexus = getattr(request.app.state, "nexus", None)
                configured_gate = getattr(nexus, "policy_gate", None) if nexus else None
            registry = (
                configured_gate.registry
                if configured_gate is not None
                and isinstance(getattr(configured_gate, "registry", None), TrustedExecutionRegistry)
                else TrustedExecutionRegistry()
            )
            founder_gate = (
                FounderGate.from_env(registry)
                if configured_gate is not None
                and isinstance(getattr(configured_gate, "registry", None), TrustedExecutionRegistry)
                else FounderGate(registry=registry, public_key=None, founder_id=None)
            )
            approval_ok, approval_error = founder_gate.verify_and_consume(
                req.founder_approval,
                action="core_rollback",
                target_scope=target_scope,
                action_fingerprint=action_fingerprint,
                expected_manifest_hash=manifest_hash(
                    json.dumps(
                        approval_args,
                        sort_keys=True,
                        separators=(",", ":"),
                        ensure_ascii=False,
                    )
                ),
            )
            if not approval_ok:
                raise HTTPException(
                    status_code=status.HTTP_403_FORBIDDEN,
                    detail=approval_error or "Founder Gate denied protected rollback.",
                )

        snapshot = await manager.rollback_run(
            run_id,
            target_commit=req.target_commit,
            reason=req.reason,
        )
        return {"status": "ok", "run": snapshot.model_dump()}
    except KeyError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc))
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc))
    except RuntimeError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc))


@router.get("/runs/{run_id}/commits")
async def get_autonomous_run_commits(
    run_id: str,
    include_diff: bool = Query(default=False),
    commit: Optional[str] = Query(default=None),
    _principal: AuthPrincipal = Depends(READ_AUTH),
    manager: AutonomousRunManager = Depends(get_autonomous_manager),
) -> Dict[str, Any]:
    try:
        data = manager.list_commits(run_id, include_diff=include_diff, commit_sha=commit)
        return {"status": "ok", **data}
    except KeyError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc))


@router.post("/runs/{run_id}/approve/{gate_id}")
async def approve_autonomous_policy_gate(
    run_id: str,
    gate_id: str,
    req: ApproveGateRequest,
    _principal: AuthPrincipal = Depends(WRITE_AUTH),
    manager: AutonomousRunManager = Depends(get_autonomous_manager),
) -> Dict[str, Any]:
    try:
        snapshot = await manager.resolve_policy_gate(
            run_id,
            gate_id=gate_id,
            decision=req.decision,
            note=req.note,
        )
        return {"status": "ok", "run": snapshot.model_dump()}
    except KeyError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc))


@router.websocket("/runs/{run_id}/stream")
async def stream_autonomous_run_events(
    websocket: WebSocket,
    run_id: str,
    after_seq: int = Query(default=0, ge=0),
) -> None:
    manager = get_autonomous_manager()
    try:
        backlog = manager.get_events_after(run_id, after_seq=after_seq)
        queue = manager.subscribe(run_id)
    except KeyError:
        await websocket.close(code=4404, reason="Autonomous run not found")
        return

    await websocket.accept()
    try:
        last_sent_seq = after_seq
        for ev in backlog:
            await websocket.send_json(ev.model_dump())
            last_sent_seq = max(last_sent_seq, ev.seq)

        while True:
            try:
                ev = await asyncio.wait_for(queue.get(), timeout=15.0)
                if ev.seq > last_sent_seq:
                    await websocket.send_json(ev.model_dump())
                    last_sent_seq = ev.seq
            except asyncio.TimeoutError:
                await websocket.send_json({"event_type": "heartbeat", "run_id": run_id})
    except WebSocketDisconnect:
        pass
    finally:
        manager.unsubscribe(run_id, queue)


class WorkerEnqueueRequest(BaseModel):
    goal: str = Field(..., min_length=1, max_length=4000)
    target_file: str = Field(..., min_length=1, max_length=512)
    pytest_targets: List[str] = Field(default_factory=list)
    constraints: str = "Keep all public signatures backward-compatible. Do not add external dependencies."
    model_name: str = "qwen2.5-coder:3b"
    max_retries: int = 2
    max_gpu_temp_c: float = 82.0
    dry_run: bool = False
    commit_prefix: str = "feat(mission)"


class WorkerPauseRequest(BaseModel):
    reason: str = "owner_pause"


@router.get("/worker/status")
async def get_mission_worker_status(
    _principal: AuthPrincipal = Depends(READ_AUTH),
    worker: MissionWorker = Depends(get_default_mission_worker),
) -> Dict[str, Any]:
    """24/7 mission worker heartbeat, pause state, and queue counts."""
    return {"status": "ok", "worker": worker.status()}


@router.get("/worker/queue")
async def list_mission_worker_queue(
    _principal: AuthPrincipal = Depends(READ_AUTH),
    worker: MissionWorker = Depends(get_default_mission_worker),
) -> Dict[str, Any]:
    """Durable mission queue state (QUEUED/RUNNING/PENDING_APPROVAL/COMPLETED/FAILED)."""
    tasks = worker.list_tasks()
    return {
        "status": "ok",
        "count": len(tasks),
        "paused": worker.status()["paused"],
        "tasks": [t.model_dump() for t in tasks],
    }


@router.post("/worker/queue", status_code=status.HTTP_201_CREATED)
async def enqueue_mission_worker_task(
    req: WorkerEnqueueRequest,
    _principal: AuthPrincipal = Depends(WRITE_AUTH),
    worker: MissionWorker = Depends(get_default_mission_worker),
) -> Dict[str, Any]:
    """Enqueues a durable mission; dispatch stays fail-closed behind PolicyGate."""
    spec = MissionSpec(**req.model_dump())
    task = worker.enqueue(spec)
    return {"status": "ok", "task": task.model_dump()}


@router.post("/worker/pause")
async def pause_mission_worker(
    req: WorkerPauseRequest = WorkerPauseRequest(),
    _principal: AuthPrincipal = Depends(WRITE_AUTH),
    worker: MissionWorker = Depends(get_default_mission_worker),
) -> Dict[str, Any]:
    worker.pause(reason=req.reason)
    return {"status": "ok", "worker": worker.status()}


@router.post("/worker/resume")
async def resume_mission_worker(
    _principal: AuthPrincipal = Depends(WRITE_AUTH),
    worker: MissionWorker = Depends(get_default_mission_worker),
) -> Dict[str, Any]:
    """Owner resume: unpause + re-queue PENDING_APPROVAL tasks for PolicyGate re-evaluation."""
    result = worker.resume()
    return {"status": "ok", **result, "worker": worker.status()}


_DATA_ROOT = Path(__file__).resolve().parents[2] / "azark_data"


def _safe_load_json(path: Path) -> Optional[Dict[str, Any]]:
    try:
        if not path.is_file() or path.stat().st_size < 2:
            return None
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else None
    except Exception:
        return None


@router.get("/artifacts")
async def list_autonomous_artifacts(
    limit: int = Query(default=20, ge=1, le=50),
    _principal: AuthPrincipal = Depends(READ_AUTH),
) -> Dict[str, Any]:
    """Lists real mission runs (msn-*), queue runs (qrun-*), and E2E benchmark summaries from disk."""
    missions_dir = _DATA_ROOT / "missions"
    bench_dir = _DATA_ROOT / "benchmarks"

    missions: List[Dict[str, Any]] = []
    queue_runs: List[Dict[str, Any]] = []
    benchmarks: List[Dict[str, Any]] = []

    if missions_dir.exists():
        for f in sorted(missions_dir.glob("msn-*.json"), key=lambda x: x.stat().st_mtime, reverse=True)[:limit]:
            d = _safe_load_json(f)
            if not d:
                continue
            attempts = d.get("attempts") if isinstance(d.get("attempts"), list) else []
            missions.append({
                "mission_id": d.get("mission_id") or f.stem,
                "branch": d.get("branch", ""),
                "target_file": d.get("target_file", ""),
                "model_name": d.get("model_name", ""),
                "status": d.get("status", "unknown"),
                "reason": d.get("reason", ""),
                "commit_sha": d.get("commit_sha"),
                "total_elapsed_s": d.get("total_elapsed_s"),
                "started_at_utc": d.get("started_at_utc"),
                "finished_at_utc": d.get("finished_at_utc"),
                "attempts": [
                    {
                        "attempt": a.get("attempt"),
                        "status": a.get("status", "unknown"),
                        "elapsed_s": a.get("elapsed_s"),
                        "gen_tps": a.get("gen_tps"),
                        "commit_sha": a.get("commit_sha"),
                        "verification_output": str(a.get("verification_output") or "")[:1200],
                    }
                    for a in attempts
                    if isinstance(a, dict)
                ],
            })

        for f in sorted(missions_dir.glob("qrun-*.json"), key=lambda x: x.stat().st_mtime, reverse=True)[:limit]:
            d = _safe_load_json(f)
            if not d:
                continue
            results = d.get("results") if isinstance(d.get("results"), list) else []
            queue_runs.append({
                "queue_run_id": d.get("queue_run_id") or f.stem,
                "queue_name": d.get("queue_name", ""),
                "branch": d.get("branch", ""),
                "status": d.get("status", "unknown"),
                "reason": d.get("reason", ""),
                "total_elapsed_s": d.get("total_elapsed_s"),
                "total_tasks": d.get("total_tasks", len(results)),
                "succeeded_tasks": d.get("succeeded_tasks", 0),
                "failed_tasks": d.get("failed_tasks", 0),
                "skipped_tasks": d.get("skipped_tasks", 0),
                "started_at_utc": d.get("started_at_utc"),
                "results": [
                    {
                        "task_id": r.get("task_id") or r.get("mission_id", ""),
                        "target_file": r.get("target_file", ""),
                        "model_name": r.get("model_name", ""),
                        "status": r.get("status", "unknown"),
                        "reason": r.get("reason", ""),
                        "commit_sha": r.get("commit_sha"),
                    }
                    for r in results
                    if isinstance(r, dict)
                ],
            })

    if bench_dir.exists():
        for f in sorted(bench_dir.glob("e2e_*/summary.json"), key=lambda x: x.stat().st_mtime, reverse=True)[:10]:
            d = _safe_load_json(f)
            if not d:
                continue
            benchmarks.append({
                "run_id": f.parent.name,
                "finished_at_utc": d.get("finished_at_utc"),
                "total_elapsed_min": d.get("total_elapsed_min"),
                "cycles_completed": d.get("cycles_completed"),
                "stop_reason": d.get("stop_reason", ""),
                "hardware_peaks": d.get("hardware_peaks") or {},
                "stages": d.get("stages") or {},
            })

    return {
        "status": "ok",
        "missions": missions,
        "queue_runs": queue_runs,
        "benchmarks": benchmarks,
    }
