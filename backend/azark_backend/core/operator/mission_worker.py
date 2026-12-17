"""
AZARK OS — Durable 24/7 Mission Queue Worker.

Builds directly on the existing autonomous pipeline (no parallel orchestrator):

* ``AutonomousMissionRunner`` (``mission_runner.py``) executes each queued
  ``MissionSpec`` under its OS flock, requires an isolated (non-``main``)
  branch, and re-evaluates PolicyGate AUTONOMOUS_SANDBOX trust + Founder Gate
  on every dispatch — the worker never approves or bypasses anything itself.
* ``ProactiveObserverEngine`` (``proactive_observer.py``) provides the
  lightweight, zero-LLM health/drift tick (``get_next_cycle`` with
  ``use_system_one=False`` by default).

Loop contract:

* Fast operational loop (idle): heartbeat timestamps are persisted on every
  tick; observer ticks run on an interval; **zero LLM calls** happen while the
  queue has no due mission.
* Cognitive loop: a due ``QUEUED`` mission transitions ``RUNNING`` (persisted
  *before* dispatch, so a crash mid-flight is recoverable) and is dispatched
  through the mission runner. Report mapping is fail-closed:
  ``committed``/``dry_run_passed`` -> ``COMPLETED``, PolicyGate/Founder
  ``blocked`` -> ``PENDING_APPROVAL`` (durable pause; only an explicit owner
  resume re-queues it, and PolicyGate is re-evaluated from scratch on the
  next dispatch), everything else -> ``FAILED``.
* Every transition is persisted atomically (tmp file + ``os.replace``) to the
  durable JSON store (default ``~/.local/share/azark-core/mission_queue.json``,
  overridable via ``AZARK_MISSION_QUEUE_PATH``), so state survives restarts.
  A ``RUNNING`` record found at startup is recovered back to ``QUEUED``.

The loop only starts when explicitly enabled: ``AZARK_24X7_WORKER_ENABLED``
(env), the ``--enable`` CLI flag, or the guarded server lifespan hook.
"""

from __future__ import annotations

import asyncio
import logging
import os
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional
from uuid import uuid4

from pydantic import BaseModel, Field

from core.notifications.ntfy_notifier import notify_pending_approval
from core.operator.mission_runner import (
    AutonomousMissionRunner,
    MissionReport,
    MissionSpec,
)
from core.security.approval_tiers import compute_action_fingerprint

logger = logging.getLogger("AZARK.Operator.MissionWorker")

_TRUTHY = {"1", "true", "yes", "on"}

STATE_QUEUED = "QUEUED"
STATE_RUNNING = "RUNNING"
STATE_PENDING_APPROVAL = "PENDING_APPROVAL"
STATE_COMPLETED = "COMPLETED"
STATE_FAILED = "FAILED"
ALL_STATES = (STATE_QUEUED, STATE_RUNNING, STATE_PENDING_APPROVAL, STATE_COMPLETED, STATE_FAILED)


def worker_enabled_from_env(env: Optional[Dict[str, str]] = None) -> bool:
    """True only when AZARK_24X7_WORKER_ENABLED is an explicit truthy value."""
    source = os.environ if env is None else env
    return str(source.get("AZARK_24X7_WORKER_ENABLED", "")).strip().lower() in _TRUTHY


def default_queue_path() -> Path:
    """Durable queue store path (env override, else per-user data dir)."""
    explicit = os.getenv("AZARK_MISSION_QUEUE_PATH", "").strip()
    if explicit:
        return Path(explicit).expanduser()
    return Path.home() / ".local" / "share" / "azark-core" / "mission_queue.json"


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


class WorkerTaskRecord(BaseModel):
    id: str
    state: str = STATE_QUEUED
    spec: MissionSpec
    created_at: str = Field(default_factory=_utc_now_iso)
    updated_at: str = Field(default_factory=_utc_now_iso)
    attempts: int = 0
    last_reason: str = ""
    last_report_status: str = ""
    history: List[Dict[str, Any]] = Field(default_factory=list)


class WorkerQueueState(BaseModel):
    version: int = 1
    paused: bool = False
    heartbeat_at: Optional[str] = None
    last_observer_tick_at: Optional[str] = None
    observer_cycles: int = 0
    last_observer_error: str = ""
    tasks: List[WorkerTaskRecord] = Field(default_factory=list)


MissionExecutor = Callable[[MissionSpec], MissionReport]


class MissionWorker:
    """Durable, fail-closed 24/7 mission queue worker (single dispatcher)."""

    def __init__(
        self,
        queue_path: Optional[str | Path] = None,
        *,
        mission_executor: Optional[MissionExecutor] = None,
        observer_tick: Optional[Callable[[], Any]] = None,
        poll_seconds: float = 15.0,
        observer_interval_seconds: float = 300.0,
        mission_timeout_seconds: float = 1800.0,
        repo_root: Optional[str | Path] = None,
        backend_root: Optional[str | Path] = None,
    ) -> None:
        self.queue_path = Path(queue_path).expanduser() if queue_path else default_queue_path()
        self._mission_executor = mission_executor
        self._observer_tick = observer_tick
        self.poll_seconds = max(0.05, float(poll_seconds))
        self.observer_interval_seconds = max(0.0, float(observer_interval_seconds))
        self.mission_timeout_seconds = float(mission_timeout_seconds)
        self._repo_root = Path(repo_root) if repo_root else None
        self._backend_root = Path(backend_root) if backend_root else None
        self._runner: Optional[AutonomousMissionRunner] = None
        self._observer: Any = None
        self._lock = asyncio.Lock()

    # -- durable store ------------------------------------------------------

    def load_state(self) -> WorkerQueueState:
        """Loads the durable queue state; a missing file means a fresh queue."""
        if not self.queue_path.is_file():
            return WorkerQueueState()
        try:
            return WorkerQueueState.model_validate_json(
                self.queue_path.read_text(encoding="utf-8")
            )
        except Exception as exc:
            raise RuntimeError(
                f"Mission queue store is unreadable ({self.queue_path}): {exc}. "
                "Refusing to overwrite durable state."
            ) from exc

    def save_state(self, state: WorkerQueueState) -> None:
        """Atomically persists queue state (tmp file + os.replace)."""
        self.queue_path.parent.mkdir(parents=True, exist_ok=True)
        tmp_path = self.queue_path.with_suffix(self.queue_path.suffix + ".tmp")
        tmp_path.write_text(state.model_dump_json(indent=2) + "\n", encoding="utf-8")
        os.replace(tmp_path, self.queue_path)

    # -- task operations ----------------------------------------------------

    @staticmethod
    def _transition(task: WorkerTaskRecord, new_state: str, reason: str = "") -> None:
        task.state = new_state
        task.updated_at = _utc_now_iso()
        if reason:
            task.last_reason = reason[:1000]
        task.history.append({"state": new_state, "at": task.updated_at, "reason": reason[:500]})

    def recover_incomplete(self, state: WorkerQueueState) -> int:
        """RUNNING tasks left by a crashed dispatch go back to QUEUED."""
        recovered = 0
        for task in state.tasks:
            if task.state == STATE_RUNNING:
                self._transition(task, STATE_QUEUED, "Recovered to QUEUED after restart during dispatch.")
                recovered += 1
        if recovered:
            self.save_state(state)
        return recovered

    def enqueue(self, spec: MissionSpec) -> WorkerTaskRecord:
        task_id = f"wq-{datetime.now(timezone.utc).strftime('%Y%m%d%H%M%S')}-{uuid4().hex[:6]}"
        task = WorkerTaskRecord(id=task_id, spec=spec)
        task.history.append({"state": STATE_QUEUED, "at": task.created_at, "reason": "Enqueued."})
        state = self.load_state()
        state.tasks.append(task)
        self.save_state(state)
        return task

    def list_tasks(self) -> List[WorkerTaskRecord]:
        return list(self.load_state().tasks)

    def get_task(self, task_id: str) -> Optional[WorkerTaskRecord]:
        for task in self.load_state().tasks:
            if task.id == task_id:
                return task
        return None

    def pause(self, reason: str = "owner_pause") -> WorkerQueueState:
        state = self.load_state()
        state.paused = True
        self.save_state(state)
        logger.info("24x7 mission worker paused: %s", reason)
        return state

    def resume(self) -> Dict[str, Any]:
        """Owner resume: unpause and re-queue PENDING_APPROVAL tasks.

        This is ONLY the owner's explicit signal to retry; PolicyGate is
        re-evaluated from scratch by the mission runner on next dispatch.
        """
        state = self.load_state()
        state.paused = False
        requeued: List[str] = []
        for task in state.tasks:
            if task.state == STATE_PENDING_APPROVAL:
                self._transition(task, STATE_QUEUED, "Owner resumed worker; re-queued for PolicyGate re-evaluation.")
                requeued.append(task.id)
        self.save_state(state)
        return {"paused": False, "requeued_task_ids": requeued}

    def status(self) -> Dict[str, Any]:
        state = self.load_state()
        counts = {name: 0 for name in ALL_STATES}
        for task in state.tasks:
            counts[task.state] = counts.get(task.state, 0) + 1
        return {
            "enabled": worker_enabled_from_env(),
            "paused": state.paused,
            "heartbeat_at": state.heartbeat_at,
            "last_observer_tick_at": state.last_observer_tick_at,
            "observer_cycles": state.observer_cycles,
            "last_observer_error": state.last_observer_error,
            "queue_path": str(self.queue_path),
            "counts": counts,
            "total_tasks": len(state.tasks),
        }

    # -- executors (lazy defaults) ------------------------------------------

    def _default_mission_executor(self, spec: MissionSpec) -> MissionReport:
        if self._runner is None:
            repo_root = self._repo_root or Path(__file__).resolve().parents[4]
            backend_root = self._backend_root or Path(__file__).resolve().parents[2]
            self._runner = AutonomousMissionRunner(repo_root=repo_root, backend_root=backend_root)
        from datetime import timedelta

        return self._runner.execute_mission(
            spec=spec, deadline_utc=datetime.now(timezone.utc) + timedelta(seconds=self.mission_timeout_seconds)
        )

    async def _default_observer_tick(self) -> Any:
        """Zero-LLM observer tick: System-1 scoring stays OFF by default."""
        if self._observer is None:
            from core.operator.proactive_observer import get_default_proactive_observer

            self._observer = get_default_proactive_observer()
        return await self._observer.get_next_cycle(limit=1, use_system_one=False)

    # -- loop ---------------------------------------------------------------

    async def tick_once(self) -> Dict[str, Any]:
        """One heartbeat/observer/dispatch cycle. Zero LLM calls when idle."""
        async with self._lock:
            state = self.load_state()
            self.recover_incomplete(state)
            state.heartbeat_at = _utc_now_iso()

            observer_ran = False
            if self._observer_due(state):
                try:
                    tick = self._observer_tick or self._default_observer_tick
                    result = tick()
                    if asyncio.iscoroutine(result):
                        await result
                    observer_ran = True
                    state.last_observer_tick_at = _utc_now_iso()
                    state.observer_cycles += 1
                    state.last_observer_error = ""
                except Exception as exc:  # observer is advisory; never block dispatch
                    state.last_observer_error = str(exc)[:500]
                    state.last_observer_tick_at = _utc_now_iso()
                    logger.warning("ProactiveObserver tick failed (advisory): %s", exc)

            dispatched_id: Optional[str] = None
            dispatched_state: Optional[str] = None
            if not state.paused:
                task = next((t for t in state.tasks if t.state == STATE_QUEUED), None)
                if task is not None:
                    dispatched_id = task.id
                    self._transition(task, STATE_RUNNING, "Dispatching through mission runner.")
                    task.attempts += 1
                    self.save_state(state)  # durable RUNNING before any execution
                    executor = self._mission_executor or self._default_mission_executor
                    try:
                        report = await asyncio.to_thread(executor, task.spec)
                    except Exception as exc:
                        report = None
                        self._transition(task, STATE_FAILED, f"Executor raised: {exc}")
                    else:
                        dispatched_state = self._map_report(task, report)
                        if dispatched_state == STATE_PENDING_APPROVAL:
                            # Persist the fail-closed pause before attempting optional I/O.
                            self.save_state(state)
                            tier = (
                                "Tier 3"
                                if "founder gate" in report.reason.lower()
                                else "Tier 2"
                            )
                            fingerprint = compute_action_fingerprint(
                                "mission_worker",
                                "mission_dispatch",
                                {
                                    "mission_id": report.mission_id,
                                    "task_id": task.id,
                                    "target_file": task.spec.target_file,
                                    "goal": task.spec.goal,
                                },
                            )[:8]
                            try:
                                await notify_pending_approval(
                                    tier=tier,
                                    mission_id=report.mission_id,
                                    action_fingerprint=fingerprint,
                                )
                            except Exception as exc:  # notification is advisory only
                                logger.warning("ntfy approval alert failed: %s", exc)
                    state.heartbeat_at = _utc_now_iso()

            self.save_state(state)
            return {
                "heartbeat_at": state.heartbeat_at,
                "paused": state.paused,
                "observer_tick_ran": observer_ran,
                "dispatched_task_id": dispatched_id,
                "dispatched_state": dispatched_state,
            }

    def _map_report(self, task: WorkerTaskRecord, report: MissionReport) -> str:
        task.last_report_status = report.status
        reason = f"[{report.status}] {report.reason}"
        if report.status in ("committed", "dry_run_passed"):
            self._transition(task, STATE_COMPLETED, reason)
        elif report.status == "blocked":
            # PolicyGate / Founder Gate / isolation denial: pause fail-closed.
            # The task is NOT retried until an explicit owner resume re-queues
            # it, and PolicyGate is then re-evaluated from scratch.
            self._transition(task, STATE_PENDING_APPROVAL, reason)
        else:
            self._transition(task, STATE_FAILED, reason)
        return task.state

    def _observer_due(self, state: WorkerQueueState) -> bool:
        if state.last_observer_tick_at is None:
            return True
        try:
            last = datetime.fromisoformat(state.last_observer_tick_at)
        except ValueError:
            return True
        if last.tzinfo is None:
            last = last.replace(tzinfo=timezone.utc)
        elapsed = (datetime.now(timezone.utc) - last).total_seconds()
        return elapsed >= self.observer_interval_seconds

    async def run_forever(
        self, stop_event: Optional[asyncio.Event] = None, max_ticks: Optional[int] = None
    ) -> int:
        """Poll/dispatch loop. Returns the number of ticks executed."""
        stop_event = stop_event or asyncio.Event()
        ticks = 0
        logger.info("24x7 mission worker loop starting (queue=%s, poll=%.1fs)", self.queue_path, self.poll_seconds)
        try:
            while not stop_event.is_set():
                await self.tick_once()
                ticks += 1
                if max_ticks is not None and ticks >= max_ticks:
                    break
                try:
                    await asyncio.wait_for(stop_event.wait(), timeout=self.poll_seconds)
                except asyncio.TimeoutError:
                    continue
        except asyncio.CancelledError:
            logger.info("24x7 mission worker loop cancelled; heartbeat/state already durable.")
            raise
        return ticks


_DEFAULT_WORKER: Optional[MissionWorker] = None


def get_default_mission_worker() -> MissionWorker:
    global _DEFAULT_WORKER
    if _DEFAULT_WORKER is None:
        _DEFAULT_WORKER = MissionWorker()
    return _DEFAULT_WORKER
