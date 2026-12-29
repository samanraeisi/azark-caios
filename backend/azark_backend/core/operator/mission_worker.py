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
import inspect
import logging
import os
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple
from uuid import uuid4

from pydantic import BaseModel, Field

from core.notifications.ntfy_notifier import notify_pending_approval
from core.operator.durable_queue import (
    AtomicJsonMissionStore,
    DurableMissionStore,
    PostgresMissionStore,
    STEP_COMPLETED,
    STEP_FAILED,
    StepCheckpoint,
    create_durable_store,
    default_atomic_json_path,
    make_checkpoint,
    upsert_checkpoint,
)
from core.operator.mission_runner import (
    AutonomousMissionRunner,
    MissionReport,
    MissionSpec,
)
from core.security.approval_tiers import compute_action_fingerprint

logger = logging.getLogger("AZARK.Operator.MissionWorker")

_TRUTHY = {"1", "true", "yes", "on"}

# LISTEN/NOTIFY reconnect supervision: exponential backoff (1s -> 30s cap).
# While the listener is down the slow safety poll remains the only wakeup
# source, and telemetry never claims event-driven mode.
LISTENER_RETRY_BASE_SECONDS = 1.0
LISTENER_RETRY_MAX_SECONDS = 30.0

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


def nightly_evolution_enabled_from_env(env: Optional[Dict[str, str]] = None) -> bool:
    """True only when AZARK_NIGHTLY_EVOLUTION_ENABLED is an explicit truthy value."""
    source = os.environ if env is None else env
    return str(source.get("AZARK_NIGHTLY_EVOLUTION_ENABLED", "")).strip().lower() in _TRUTHY


def default_queue_path() -> Path:
    """Durable queue store path (env override, else per-user data dir)."""
    return default_atomic_json_path()


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _run_coro_sync(coro: Any) -> Any:
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return asyncio.run(coro)
    if inspect.iscoroutine(coro):
        coro.close()
    raise RuntimeError(
        "Async durable store cannot be used from a running event loop via the sync API; "
        "await the async worker method instead."
    )


class StepApprovalRequired(Exception):
    """Raised by a step to pause fail-closed in PENDING_APPROVAL.

    The step (and everything after it) is NOT checkpointed as completed and
    will only re-run after an explicit owner ``resume()``.
    """

    def __init__(self, reason: str = "Step requires owner approval.") -> None:
        super().__init__(reason)
        self.reason = reason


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
    checkpoints: List[StepCheckpoint] = Field(default_factory=list)


class WorkerQueueState(BaseModel):
    version: int = 1
    paused: bool = False
    heartbeat_at: Optional[str] = None
    last_observer_tick_at: Optional[str] = None
    observer_cycles: int = 0
    last_observer_error: str = ""
    last_evolution_cycle_id: Optional[str] = None
    last_evolution_run_at: Optional[str] = None
    last_evolution_error: str = ""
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
        durable_store: Optional[DurableMissionStore] = None,
        step_plan_provider: Optional[Callable[[MissionSpec], Sequence[Any]]] = None,
        evolution_pipeline: Optional[Any] = None,
        evolution_max_traces_per_cycle: int = 100,
        evolution_max_proposals_per_cycle: int = 5,
        evolution_max_runtime_seconds: float = 30.0,
    ) -> None:
        if durable_store is not None:
            self._store: DurableMissionStore = durable_store
        elif queue_path is not None:
            self._store = AtomicJsonMissionStore(queue_path)
        else:
            self._store = create_durable_store()
        self.queue_path = (
            Path(queue_path).expanduser()
            if queue_path
            else (self._store.path if self._store.path else default_queue_path())
        )
        self._mission_executor = mission_executor
        self._observer_tick = observer_tick
        self._step_plan_provider = step_plan_provider
        self.poll_seconds = max(0.05, float(poll_seconds))
        self.observer_interval_seconds = max(0.0, float(observer_interval_seconds))
        self.mission_timeout_seconds = float(mission_timeout_seconds)
        self._repo_root = Path(repo_root) if repo_root else None
        self._backend_root = Path(backend_root) if backend_root else None
        self._runner: Optional[AutonomousMissionRunner] = None
        self._observer: Any = None
        self._evolution_pipeline: Optional[Any] = evolution_pipeline
        self._evolution_max_traces_per_cycle = max(0, int(evolution_max_traces_per_cycle))
        self._evolution_max_proposals_per_cycle = max(0, int(evolution_max_proposals_per_cycle))
        self._evolution_max_runtime_seconds = max(0.0, float(evolution_max_runtime_seconds))
        self._lock = asyncio.Lock()
        self._listener_active: bool = False
        self._listener_last_error: Optional[str] = None
        self._listener_reconnect_attempts: int = 0
        self._listener_next_retry_at: float = 0.0

    # -- durable store ------------------------------------------------------

    @property
    def store(self) -> DurableMissionStore:
        return self._store

    @property
    def store_backend(self) -> str:
        """Active durable-store backend type (``atomic_json`` | ``postgres``)."""
        return str(getattr(self._store, "kind", "") or type(self._store).__name__)

    @property
    def listener_active(self) -> bool:
        """True only while the store holds a live LISTEN subscription.

        For listening-capable stores the worker's own supervision flag is
        authoritative: once a wakeup failure deactivates it, a stale store
        flag can never resurrect event-driven reporting.
        """
        store_active = bool(getattr(self._store, "listener_active", False))
        if self._store_supports_listening():
            return bool(self._listener_active and store_active)
        return store_active

    @property
    def listener_last_error(self) -> Optional[str]:
        """Most recent LISTEN failure (None while healthy / not applicable)."""
        if self._listener_last_error:
            return self._listener_last_error
        store_error = getattr(self._store, "listener_last_error", None)
        return str(store_error) if store_error else None

    def load_state(self) -> WorkerQueueState:
        """Loads durable queue state; a missing store means a fresh queue."""
        try:
            return self._store.load_state(WorkerQueueState)
        except RuntimeError:
            if isinstance(self._store, PostgresMissionStore):
                return _run_coro_sync(self._store.load_state_async(WorkerQueueState))
            raise

    def save_state(self, state: WorkerQueueState) -> None:
        """Persists queue state through the configured durable store."""
        try:
            self._store.save_state(state)
        except RuntimeError:
            if isinstance(self._store, PostgresMissionStore):
                _run_coro_sync(self._store.save_state_async(state))
                return
            raise

    # -- task operations ----------------------------------------------------

    @staticmethod
    def _transition(task: WorkerTaskRecord, new_state: str, reason: str = "") -> None:
        task.state = new_state
        task.updated_at = _utc_now_iso()
        if reason:
            task.last_reason = reason[:1000]
        task.history.append({"state": new_state, "at": task.updated_at, "reason": reason[:500]})

    def _recover_incomplete_state(self, state: WorkerQueueState) -> int:
        recovered = 0
        for task in state.tasks:
            if task.state == STATE_RUNNING:
                self._transition(task, STATE_QUEUED, "Recovered to QUEUED after restart during dispatch.")
                recovered += 1
        return recovered

    def recover_incomplete(self, state: WorkerQueueState) -> int:
        """RUNNING tasks left by a crashed dispatch go back to QUEUED."""
        recovered = self._recover_incomplete_state(state)
        if recovered:
            self.save_state(state)
        return recovered

    async def load_state_async(self) -> WorkerQueueState:
        """Async durable queue state load (safe inside a running event loop)."""
        return await self._store.load_state_async(WorkerQueueState)

    async def save_state_async(self, state: WorkerQueueState) -> None:
        """Async durable queue state save (safe inside a running event loop)."""
        await self._store.save_state_async(state)

    async def recover_incomplete_async(self, state: Optional[WorkerQueueState] = None) -> int:
        """Async variant of recover_incomplete (safe inside a running event loop)."""
        resolved = await self.load_state_async() if state is None else state
        recovered = self._recover_incomplete_state(resolved)
        if recovered:
            await self.save_state_async(resolved)
        return recovered

    async def _load_state_async(self) -> WorkerQueueState:
        return await self.load_state_async()

    async def _save_state_async(self, state: WorkerQueueState) -> None:
        await self.save_state_async(state)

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

    def _format_status(self, state: WorkerQueueState) -> Dict[str, Any]:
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
            "durable_store": self._store.kind,
            "store_backend": self.store_backend,
            "listener_active": self.listener_active,
            "listener_last_error": self.listener_last_error,
            "counts": counts,
            "total_tasks": len(state.tasks),
        }

    def status(self) -> Dict[str, Any]:
        return self._format_status(self.load_state())

    async def status_async(self) -> Dict[str, Any]:
        """Async variant of status() (safe inside a running event loop)."""
        return self._format_status(await self.load_state_async())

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

    @staticmethod
    def _default_evolution_state_dir() -> Path:
        explicit = os.getenv("AZARK_EVOLUTION_STATE_DIR", "").strip()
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

    def _get_or_create_evolution_pipeline(self) -> Any:
        if self._evolution_pipeline is not None:
            return self._evolution_pipeline
        from core.evolution.pipeline import FileProposalStore, NightlyEvolutionPipeline

        store_path = self._default_evolution_state_dir() / "evolution_proposals.json"
        self._evolution_pipeline = NightlyEvolutionPipeline(
            proposal_store=FileProposalStore(store_path),
            max_traces_per_cycle=self._evolution_max_traces_per_cycle,
            max_proposals_per_cycle=self._evolution_max_proposals_per_cycle,
            max_runtime_seconds=self._evolution_max_runtime_seconds,
        )
        return self._evolution_pipeline

    async def maybe_run_nightly_evolution(
        self,
        *,
        cycle_id: Optional[str] = None,
        force: bool = False,
        env: Optional[Dict[str, str]] = None,
    ) -> Dict[str, Any]:
        """Opt-in, budget-capped nightly evolution hook (strictly non-autonomous).

        Runs only when ``AZARK_NIGHTLY_EVOLUTION_ENABLED`` is explicitly enabled
        (or ``force=True``). Passing candidates remain ``PENDING_OWNER_APPROVAL``;
        live skills, playbooks, and prompts are never auto-applied.
        All exceptions are caught so worker ticks never crash.
        """
        if not force and not nightly_evolution_enabled_from_env(env):
            return {
                "ran": False,
                "reason": "disabled",
                "cycle_id": None,
                "auto_applied": False,
            }

        resolved_cycle_id = (
            str(cycle_id).strip()
            if cycle_id is not None and str(cycle_id).strip()
            else f"nightly-{datetime.now(timezone.utc).strftime('%Y-%m-%d')}"
        )
        try:
            pipeline = self._get_or_create_evolution_pipeline()
            report = await asyncio.to_thread(pipeline.run_cycle, resolved_cycle_id)
            report_dict = (
                report.model_dump(mode="json")
                if hasattr(report, "model_dump")
                else (dict(report) if isinstance(report, dict) else {"status": str(report)})
            )
            errors = report_dict.get("errors") or []
            idempotent_replay = any("idempotent_rerun" in str(item) for item in errors)
            cognitive_consolidation: Optional[Dict[str, Any]] = None
            if not idempotent_replay:
                try:
                    from core.cognitive.consolidation import get_consolidation_runner

                    consolidation_report = await asyncio.to_thread(
                        get_consolidation_runner().run_for_nightly_cycle,
                        cycle_id=resolved_cycle_id,
                        sleep_gate=getattr(pipeline, "sleep_gate", None),
                        dry_run=True,
                    )
                    cognitive_consolidation = consolidation_report.to_dict()
                except Exception as exc:  # noqa: BLE001 - non-fatal additive P5 hook
                    logger.warning("Cognitive consolidation dry-run hook failed (non-fatal): %s", exc)
                    cognitive_consolidation = {
                        "status": "FAILED",
                        "dry_run": True,
                        "applied": False,
                        "available": False,
                        "rejection_reason": str(exc)[:300],
                    }
            return {
                "ran": not idempotent_replay,
                "idempotent_replay": idempotent_replay,
                "cycle_id": resolved_cycle_id,
                "status": str(report_dict.get("status", "COMPLETED")),
                "proposals_created": int(report_dict.get("proposals_created", 0) or 0),
                "proposals_blocked_by_eval": int(
                    report_dict.get("proposals_blocked_by_eval", 0) or 0
                ),
                "budget_exhausted": bool(report_dict.get("budget_exhausted", False)),
                "auto_applied": False,
                "cognitive_consolidation": cognitive_consolidation,
                "error": "",
            }
        except Exception as exc:
            logger.warning("Nightly evolution hook failed (non-fatal): %s", exc)
            return {
                "ran": False,
                "idempotent_replay": False,
                "cycle_id": resolved_cycle_id,
                "status": "FAILED",
                "proposals_created": 0,
                "proposals_blocked_by_eval": 0,
                "budget_exhausted": False,
                "auto_applied": False,
                "error": str(exc)[:500],
            }

    # -- loop ---------------------------------------------------------------

    @staticmethod
    def _normalize_steps(steps: Sequence[Any]) -> List[Tuple[str, Callable[[], Any]]]:
        normalized: List[Tuple[str, Callable[[], Any]]] = []
        for idx, step in enumerate(steps):
            if isinstance(step, tuple) and len(step) == 2:
                step_id, fn = step
                if not callable(fn):
                    raise TypeError(f"step {step_id!r} handler is not callable")
                normalized.append((str(step_id), fn))
            elif callable(step):
                normalized.append((getattr(step, "__name__", f"step-{idx + 1}"), step))
            elif hasattr(step, "step_id") and callable(getattr(step, "run", None)):
                normalized.append((str(step.step_id), step.run))
            else:
                raise TypeError(f"Unsupported step definition at index {idx}: {step!r}")
        return normalized

    async def _invoke_step(self, fn: Callable[[], Any]) -> Any:
        if inspect.iscoroutinefunction(fn):
            return await fn()
        result = await asyncio.to_thread(fn)
        if inspect.isawaitable(result):
            result = await result
        return result

    async def _notify_approval(self, task: WorkerTaskRecord, mission_id: str, reason: str) -> None:
        tier = "Tier 3" if "founder gate" in reason.lower() else "Tier 2"
        fingerprint = compute_action_fingerprint(
            "mission_worker",
            "mission_dispatch",
            {
                "mission_id": mission_id,
                "task_id": task.id,
                "target_file": task.spec.target_file,
                "goal": task.spec.goal,
            },
        )[:8]
        try:
            await notify_pending_approval(
                tier=tier,
                mission_id=mission_id,
                action_fingerprint=fingerprint,
            )
        except Exception as exc:  # notification is advisory only
            logger.warning("ntfy approval alert failed: %s", exc)

    async def _execute_step_plan(
        self,
        state: WorkerQueueState,
        task: WorkerTaskRecord,
        steps: Sequence[Any],
    ) -> Tuple[str, Dict[str, Any]]:
        """Run steps with durable per-step checkpoints (DBOS-style memoization).

        Completed checkpoints (status ``COMPLETED`` + result_hash) are skipped
        deterministically. A step raising ``StepApprovalRequired`` (or returning
        a blocked ``MissionReport``) pauses the task in ``PENDING_APPROVAL``
        *without* checkpointing that step; only an explicit owner ``resume()``
        re-queues it and execution restarts at that exact step.
        """
        normalized = self._normalize_steps(steps)
        completed = {
            cp.step_id for cp in (task.checkpoints or []) if cp.status == STEP_COMPLETED and cp.result_hash
        }
        skipped: List[str] = []
        executed: List[str] = []
        last_mission_id = f"msn-{task.id}"
        result_hashes: Dict[str, str] = {
            cp.step_id: cp.result_hash for cp in (task.checkpoints or []) if cp.status == STEP_COMPLETED
        }
        for step_id, fn in normalized:
            if step_id in completed:
                skipped.append(step_id)
                continue
            try:
                result = await self._invoke_step(fn)
            except StepApprovalRequired as exc:
                self._transition(task, STATE_PENDING_APPROVAL, f"[blocked] {exc.reason}")
                await self._save_state_async(state)
                await self._notify_approval(task, last_mission_id, exc.reason)
                return STATE_PENDING_APPROVAL, {
                    "skipped_steps": skipped, "executed_steps": executed,
                    "stopped_step": step_id, "reason": exc.reason, "result_hashes": result_hashes,
                }
            except Exception as exc:
                failure = make_checkpoint(step_id, STEP_FAILED, error=str(exc))
                task.checkpoints = upsert_checkpoint(list(task.checkpoints or []), failure)
                self._transition(task, STATE_FAILED, f"Step '{step_id}' failed: {exc}")
                await self._save_state_async(state)
                return STATE_FAILED, {
                    "skipped_steps": skipped, "executed_steps": executed,
                    "stopped_step": step_id, "reason": str(exc), "result_hashes": result_hashes,
                }
            if isinstance(result, MissionReport):
                last_mission_id = result.mission_id or last_mission_id
                if result.status == "blocked":
                    self._transition(task, STATE_PENDING_APPROVAL, f"[blocked] {result.reason}")
                    await self._save_state_async(state)
                    await self._notify_approval(task, last_mission_id, result.reason)
                    return STATE_PENDING_APPROVAL, {
                        "skipped_steps": skipped, "executed_steps": executed,
                        "stopped_step": step_id, "reason": result.reason, "result_hashes": result_hashes,
                    }
                if result.status not in ("committed", "dry_run_passed"):
                    failure = make_checkpoint(step_id, STEP_FAILED, error=result.reason)
                    task.checkpoints = upsert_checkpoint(list(task.checkpoints or []), failure)
                    self._transition(task, STATE_FAILED, f"[{result.status}] {result.reason}")
                    task.last_report_status = result.status
                    await self._save_state_async(state)
                    return STATE_FAILED, {
                        "skipped_steps": skipped, "executed_steps": executed,
                        "stopped_step": step_id, "reason": result.reason, "result_hashes": result_hashes,
                    }
            checkpoint = make_checkpoint(step_id, STEP_COMPLETED, result=result)
            task.checkpoints = upsert_checkpoint(list(task.checkpoints or []), checkpoint)
            result_hashes[step_id] = checkpoint.result_hash
            await self._store.record_step_checkpoint_async(
                task.id, step_id, STEP_COMPLETED,
                result=result, result_hash=checkpoint.result_hash,
            )
            executed.append(step_id)
            completed.add(step_id)
            await self._save_state_async(state)  # next step only starts after durable checkpoint

        task.last_report_status = "committed"
        self._transition(
            task,
            STATE_COMPLETED,
            f"All {len(normalized)} step(s) completed (memoized skipped: {len(skipped)}).",
        )
        await self._save_state_async(state)
        return STATE_COMPLETED, {
            "skipped_steps": skipped, "executed_steps": executed,
            "stopped_step": None, "reason": "All steps completed.",
            "result_hashes": result_hashes,
        }

    async def run_step_plan(self, task_id: str, steps: Sequence[Any]) -> Dict[str, Any]:
        """Public helper: execute (or resume) a task's step plan deterministically.

        Refuses to run a task parked in ``PENDING_APPROVAL``: an explicit
        owner ``resume()`` must re-queue it first.
        """
        async with self._lock:
            state = await self._load_state_async()
            task = next((t for t in state.tasks if t.id == task_id), None)
            if task is None:
                raise KeyError(f"Unknown mission task: {task_id}")
            if task.state == STATE_PENDING_APPROVAL:
                return {"task_id": task_id, "state": STATE_PENDING_APPROVAL, "requires_owner_resume": True}
            if task.state in (STATE_COMPLETED, STATE_FAILED):
                return {"task_id": task_id, "state": task.state, "skipped_already_terminal": True}
            self._transition(task, STATE_RUNNING, "Executing step plan.")
            task.attempts += 1
            await self._save_state_async(state)
            dispatched_state, details = await self._execute_step_plan(state, task, steps)
            state.heartbeat_at = _utc_now_iso()
            await self._save_state_async(state)
            return {"task_id": task_id, "state": dispatched_state, **details}

    async def tick_once(self) -> Dict[str, Any]:
        """One heartbeat/observer/dispatch cycle. Zero LLM calls when idle."""
        async with self._lock:
            state = await self._load_state_async()
            if self._recover_incomplete_state(state):
                await self._save_state_async(state)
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
                task: Optional[WorkerTaskRecord] = None
                claimed_via_store = False
                if isinstance(self._store, PostgresMissionStore):
                    claimed_id = await self._store.claim_next_task()
                    if claimed_id:
                        task = next((t for t in state.tasks if t.id == claimed_id), None)
                        claimed_via_store = task is not None
                if task is None and not claimed_via_store:
                    task = next((t for t in state.tasks if t.state == STATE_QUEUED), None)
                    if task is not None:
                        self._transition(task, STATE_RUNNING, "Dispatching through mission runner.")
                        task.attempts += 1
                        await self._save_state_async(state)  # durable RUNNING before execution
                elif task is not None:
                    self._transition(task, STATE_RUNNING, "Claimed via SKIP LOCKED.")
                    task.attempts += 1
                    await self._save_state_async(state)

                if task is not None:
                    dispatched_id = task.id
                    if self._step_plan_provider is not None:
                        steps = self._step_plan_provider(task.spec)
                        dispatched_state, _details = await self._execute_step_plan(state, task, steps)
                    elif self._mission_executor is not None:
                        try:
                            report = await asyncio.to_thread(self._mission_executor, task.spec)
                        except Exception as exc:
                            self._transition(task, STATE_FAILED, f"Executor raised: {exc}")
                        else:
                            dispatched_state = self._map_report(task, report)
                            if dispatched_state == STATE_PENDING_APPROVAL:
                                # Persist the fail-closed pause before attempting optional I/O.
                                await self._save_state_async(state)
                                await self._notify_approval(task, report.mission_id, report.reason)
                    else:
                        # Default runner path is sync/blocking; run in a worker thread.
                        try:
                            report = await asyncio.to_thread(self._default_mission_executor, task.spec)
                        except Exception as exc:
                            self._transition(task, STATE_FAILED, f"Executor raised: {exc}")
                        else:
                            dispatched_state = self._map_report(task, report)
                            if dispatched_state == STATE_PENDING_APPROVAL:
                                await self._save_state_async(state)
                                await self._notify_approval(task, report.mission_id, report.reason)
                    state.heartbeat_at = _utc_now_iso()

            if (
                not state.paused
                and dispatched_id is None
                and nightly_evolution_enabled_from_env()
            ):
                today_cycle_id = f"nightly-{datetime.now(timezone.utc).strftime('%Y-%m-%d')}"
                if state.last_evolution_cycle_id != today_cycle_id:
                    evo_result = await self.maybe_run_nightly_evolution(cycle_id=today_cycle_id)
                    state.last_evolution_run_at = _utc_now_iso()
                    state.last_evolution_error = str(evo_result.get("error", ""))[:500]
                    if evo_result.get("status") in ("COMPLETED", "BUDGET_EXHAUSTED"):
                        state.last_evolution_cycle_id = today_cycle_id

            await self._save_state_async(state)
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

    def _idle_timeout(self) -> float:
        if isinstance(self._store, PostgresMissionStore):
            # Event-driven LISTEN/NOTIFY with a slow safety poll when idle.
            return max(0.05, float(self._store.safety_poll_seconds or self.poll_seconds))
        return self.poll_seconds

    async def _wait_for_next_wakeup(self, stop_event: asyncio.Event) -> None:
        """Wait for stop, a store wakeup event, or the idle/safety timeout."""
        timeout = self._idle_timeout()
        if not isinstance(self._store, PostgresMissionStore):
            try:
                await asyncio.wait_for(stop_event.wait(), timeout=timeout)
            except asyncio.TimeoutError:
                pass
            return
        stop_waiter = asyncio.create_task(stop_event.wait())
        wake_waiter = asyncio.create_task(self._store.wait_for_wakeup(timeout))
        done, pending = await asyncio.wait(
            {stop_waiter, wake_waiter}, timeout=timeout + 1.0, return_when=asyncio.FIRST_COMPLETED
        )
        for waiter in pending:
            waiter.cancel()
        for waiter in done:
            try:
                waiter.result()
            except asyncio.CancelledError:
                pass
            except Exception as exc:
                if waiter is wake_waiter:
                    # The LISTEN subscription failed underneath us: stop
                    # claiming event-driven mode, remember why, and let
                    # _ensure_store_listener reconnect with backoff while
                    # the safety poll keeps the loop alive meanwhile.
                    self._listener_active = False
                    self._listener_last_error = f"{type(exc).__name__}: {exc}"[:500]
                    self._schedule_listener_retry()
                    logger.warning(
                        "Mission store wakeup listener failed (%s); safety polling "
                        "fallback until reconnect succeeds.",
                        exc,
                    )
                else:
                    logger.debug("mission wakeup wait error (ignored): %s", exc)

    def _store_supports_listening(self) -> bool:
        if isinstance(self._store, PostgresMissionStore):
            return True
        # Custom stores opt in by overriding the base no-op hook.
        return (
            getattr(type(self._store), "start_listening", None)
            is not getattr(DurableMissionStore, "start_listening", None)
        )

    def _schedule_listener_retry(self) -> None:
        """Arm exponential reconnect backoff (1s doubling, 30s cap)."""
        self._listener_reconnect_attempts += 1
        exponent = min(self._listener_reconnect_attempts - 1, 10)
        delay = min(
            LISTENER_RETRY_MAX_SECONDS,
            LISTENER_RETRY_BASE_SECONDS * (2 ** exponent),
        )
        self._listener_next_retry_at = time.monotonic() + delay

    async def _start_store_listener(self) -> bool:
        """Initialize store LISTEN when supported; never claim event mode on failure."""
        if not self._store_supports_listening():
            self._listener_active = False
            return False
        try:
            started = await self._store.start_listening()
        except Exception as exc:
            logger.warning("Mission store LISTEN failed (%s); safety polling fallback.", exc)
            self._listener_active = False
            self._listener_last_error = f"{type(exc).__name__}: {exc}"[:500]
            self._schedule_listener_retry()
            return False
        self._listener_active = bool(started)
        if self._listener_active:
            self._listener_last_error = None
            self._listener_reconnect_attempts = 0
            self._listener_next_retry_at = 0.0
        else:
            if not self._listener_last_error:
                store_error = getattr(self._store, "listener_last_error", None)
                self._listener_last_error = (
                    str(store_error)[:500]
                    if store_error
                    else f"LISTEN unavailable (backend={self.store_backend}); safety polling fallback"
                )
            logger.warning(
                "Mission store LISTEN unavailable (backend=%s); safety polling fallback "
                "(not event-driven).",
                self.store_backend,
            )
            self._schedule_listener_retry()
        return self._listener_active

    async def _ensure_store_listener(self) -> bool:
        """Reconnect the listener when it dropped, honoring retry backoff.

        A no-op for plain polling stores. While a retry is backing off this
        returns False immediately (the loop keeps safety-polling) instead of
        hammering a dead connection every tick.
        """
        if not self._store_supports_listening():
            return False
        if self.listener_active:
            return True
        if time.monotonic() < self._listener_next_retry_at:
            return False
        return await self._start_store_listener()

    async def _stop_store_listener(self) -> None:
        self._listener_active = False
        self._listener_reconnect_attempts = 0
        self._listener_next_retry_at = 0.0
        stop = getattr(self._store, "stop_listening", None)
        if callable(stop):
            try:
                result = stop()
                if inspect.isawaitable(result):
                    await result
            except Exception as exc:
                logger.debug("Mission store listener stop failed (ignored): %s", exc)

    async def run_forever(
        self, stop_event: Optional[asyncio.Event] = None, max_ticks: Optional[int] = None
    ) -> int:
        """Event-driven poll/dispatch loop. Returns ticks executed.

        When the store supports LISTEN/NOTIFY it is initialized up front and
        reconnected after failures; ``listener_active`` in telemetry only
        reports True while a subscription is actually held. The listener is
        always stopped cleanly on shutdown/cancellation.
        """
        stop_event = stop_event or asyncio.Event()
        ticks = 0
        logger.info(
            "24x7 mission worker loop starting (store=%s, queue=%s, idle=%.1fs)",
            self._store.kind, self.queue_path, self._idle_timeout(),
        )
        await self._start_store_listener()
        try:
            while not stop_event.is_set():
                await self.tick_once()
                ticks += 1
                if max_ticks is not None and ticks >= max_ticks:
                    break
                await self._wait_for_next_wakeup(stop_event)
                await self._ensure_store_listener()
        except asyncio.CancelledError:
            logger.info("24x7 mission worker loop cancelled; heartbeat/state already durable.")
            raise
        finally:
            await self._stop_store_listener()
        return ticks


_DEFAULT_WORKER: Optional[MissionWorker] = None


def get_default_mission_worker() -> MissionWorker:
    global _DEFAULT_WORKER
    if _DEFAULT_WORKER is None:
        _DEFAULT_WORKER = MissionWorker()
    return _DEFAULT_WORKER
