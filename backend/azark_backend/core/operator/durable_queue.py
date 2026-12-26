"""
AZARK OS — Durable Mission Store (step-level checkpoints + event wakeup).

``DurableMissionStore`` is the persistence abstraction behind
``MissionWorker``. Two backends:

* ``AtomicJsonMissionStore`` — the backward-compatible default. One JSON
  document written atomically (tmp file + ``os.replace``), exactly like the
  pre-v1.2 worker. Used whenever Postgres is unavailable or not explicitly
  enabled (offline tests, single-laptop runs).
* ``PostgresMissionStore`` — opt-in via ``AZARK_DURABLE_STORE=postgres`` plus
  a configured DSN (``AZARK_POSTGRES_DSN`` / ``DATABASE_URL`` /
  ``POSTGRES_URL`` / discrete ``POSTGRES_HOST``+``POSTGRES_DB`` parts;
  asyncpg is already a project dependency). An explicit
  ``AZARK_POSTGRES_DSN`` alone also selects Postgres. Fallback to the JSON
  store happens only when no Postgres DSN resolves at all.
  Adds per-step checkpoints, ``FOR UPDATE SKIP LOCKED`` claiming and
  ``LISTEN``/``NOTIFY`` wakeup on the ``azark_mission_events`` channel, with
  a slow safety poll (default 60s) when idle. No external broker daemon.

Step memoization (DBOS-style): every finished step persists a
``StepCheckpoint`` (``step_id``, ``status``, ``result_hash``,
``completed_at``) *before* the next step starts. After a crash or a
multi-day ``PENDING_APPROVAL`` pause, completed steps are skipped
deterministically and execution resumes at the exact next step. Only
``COMPLETED`` checkpoints are skipped; ``FAILED`` steps are retried.

The queue-state models stay in ``mission_worker`` to preserve every existing
import; this module only touches them through duck typing (``model_dump`` /
``model_validate``) and stores ``StepCheckpoint`` rows.
"""

from __future__ import annotations

import asyncio
import hashlib
import importlib.util
import inspect
import json
import logging
import os
import re
from abc import ABC, abstractmethod
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, AsyncIterator, Callable, Dict, List, Optional, Sequence, Tuple

from pydantic import BaseModel, Field

try:  # asyncpg is a declared dependency, but the JSON store must work without it.
    import asyncpg  # type: ignore
except Exception:  # pragma: no cover - exercised only on bare environments
    asyncpg = None  # type: ignore[assignment]

logger = logging.getLogger("AZARK.Operator.DurableQueue")

MISSION_EVENTS_CHANNEL = "azark_mission_events"
DEFAULT_SAFETY_POLL_SECONDS = 60.0

STEP_COMPLETED = "COMPLETED"
STEP_FAILED = "FAILED"
STEP_RUNNING = "RUNNING"
STEP_PENDING = "PENDING"

# -- Postgres SQL (single source of truth; asserted by offline mock tests) --

CREATE_MISSIONS_TABLE_SQL = """
CREATE TABLE IF NOT EXISTS azark_missions (
    task_id VARCHAR(128) PRIMARY KEY,
    state VARCHAR(64) NOT NULL,
    created_at TIMESTAMPTZ NOT NULL,
    updated_at TIMESTAMPTZ NOT NULL,
    record_payload JSONB NOT NULL
);
"""

CREATE_QUEUE_STATE_TABLE_SQL = """
CREATE TABLE IF NOT EXISTS azark_mission_queue_state (
    id INTEGER PRIMARY KEY,
    payload JSONB NOT NULL,
    updated_at TIMESTAMPTZ NOT NULL
);
"""

CREATE_CHECKPOINTS_TABLE_SQL = """
CREATE TABLE IF NOT EXISTS azark_mission_checkpoints (
    task_id VARCHAR(128) NOT NULL,
    step_id VARCHAR(255) NOT NULL,
    status VARCHAR(64) NOT NULL,
    result_hash VARCHAR(128) NOT NULL DEFAULT '',
    completed_at TIMESTAMPTZ,
    result_payload JSONB,
    PRIMARY KEY (task_id, step_id)
);
"""

CREATE_INDEXES_SQL = """
CREATE INDEX IF NOT EXISTS idx_azark_missions_state_created
    ON azark_missions(state, created_at ASC);
CREATE INDEX IF NOT EXISTS idx_azark_checkpoints_task
    ON azark_mission_checkpoints(task_id);
"""

SCHEMA_SQL = (
    CREATE_MISSIONS_TABLE_SQL
    + CREATE_QUEUE_STATE_TABLE_SQL
    + CREATE_CHECKPOINTS_TABLE_SQL
    + CREATE_INDEXES_SQL
)

# Multi-worker safe claim: locked rows are skipped, never double-dispatched.
# Single atomic CTE: selection with FOR UPDATE SKIP LOCKED and the RUNNING
# transition happen in one statement, so two workers can never claim (or
# lose) the same mission between a SELECT and a separate UPDATE.
CLAIM_NEXT_TASK_SQL = """
WITH next_task AS (
    SELECT task_id
    FROM azark_missions
    WHERE state = 'QUEUED'
    ORDER BY created_at ASC
    LIMIT 1
    FOR UPDATE SKIP LOCKED
)
UPDATE azark_missions AS m
SET state = $1, updated_at = now()
FROM next_task
WHERE m.task_id = next_task.task_id
RETURNING m.task_id, m.record_payload
"""

UPDATE_TASK_STATE_SQL = """
UPDATE azark_missions SET state = $1, updated_at = now() WHERE task_id = $2
"""

MISSION_UPSERT_SQL = """
INSERT INTO azark_missions (task_id, state, created_at, updated_at, record_payload)
VALUES ($1, $2, $3, $4, $5::jsonb)
ON CONFLICT (task_id) DO UPDATE SET
    state = EXCLUDED.state,
    updated_at = EXCLUDED.updated_at,
    record_payload = EXCLUDED.record_payload
"""

QUEUE_STATE_UPSERT_SQL = """
INSERT INTO azark_mission_queue_state (id, payload, updated_at)
VALUES (1, $1::jsonb, now())
ON CONFLICT (id) DO UPDATE SET payload = EXCLUDED.payload, updated_at = now()
"""

QUEUE_STATE_SELECT_SQL = "SELECT payload FROM azark_mission_queue_state WHERE id = 1"

MISSION_SELECT_ALL_SQL = """
SELECT task_id, record_payload FROM azark_missions ORDER BY created_at ASC
"""

CHECKPOINT_UPSERT_SQL = """
INSERT INTO azark_mission_checkpoints
    (task_id, step_id, status, result_hash, completed_at, result_payload)
VALUES ($1, $2, $3, $4, $5, $6::jsonb)
ON CONFLICT (task_id, step_id) DO UPDATE SET
    status = EXCLUDED.status,
    result_hash = EXCLUDED.result_hash,
    completed_at = EXCLUDED.completed_at,
    result_payload = EXCLUDED.result_payload
"""

CHECKPOINT_SELECT_SQL = """
SELECT task_id, step_id, status, result_hash, completed_at, result_payload
FROM azark_mission_checkpoints
WHERE task_id = $1
ORDER BY step_id ASC
"""

CHECKPOINT_SELECT_ALL_SQL = """
SELECT task_id, step_id, status, result_hash, completed_at, result_payload
FROM azark_mission_checkpoints
ORDER BY task_id ASC, step_id ASC
"""

LISTEN_SQL = f"LISTEN {MISSION_EVENTS_CHANNEL}"
UNLISTEN_SQL = f"UNLISTEN {MISSION_EVENTS_CHANNEL}"
NOTIFY_SQL = "SELECT pg_notify($1, $2)"


def build_claim_next_sql() -> str:
    return CLAIM_NEXT_TASK_SQL


def build_listen_sql(channel: str = MISSION_EVENTS_CHANNEL) -> str:
    return f"LISTEN {channel}"


def build_unlisten_sql(channel: str = MISSION_EVENTS_CHANNEL) -> str:
    return f"UNLISTEN {channel}"


def build_notify_sql() -> str:
    return NOTIFY_SQL


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _canonical_json(value: Any) -> str:
    try:
        return json.dumps(value, sort_keys=True, default=str, separators=(",", ":"))
    except (TypeError, ValueError):
        return repr(value)


def compute_result_hash(result: Any) -> str:
    """Stable sha256 digest of a step result (memoization fingerprint)."""
    if isinstance(result, bytes):
        payload = result
    elif isinstance(result, BaseModel):
        payload = _canonical_json(result.model_dump(mode="json")).encode("utf-8")
    else:
        payload = _canonical_json(result).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


class StepCheckpoint(BaseModel):
    """One durable per-step memo record (written before the next step runs)."""

    step_id: str
    status: str = STEP_COMPLETED
    result_hash: str = ""
    completed_at: Optional[str] = None
    started_at: Optional[str] = None
    error: str = ""
    result_summary: str = ""
    metadata: Dict[str, Any] = Field(default_factory=dict)


def make_checkpoint(
    step_id: str,
    status: str = STEP_COMPLETED,
    *,
    result: Any = None,
    result_hash: str = "",
    error: str = "",
    result_summary: str = "",
) -> StepCheckpoint:
    digest = result_hash or (compute_result_hash(result) if result is not None else "")
    terminal = status in (STEP_COMPLETED, STEP_FAILED)
    return StepCheckpoint(
        step_id=step_id,
        status=status,
        result_hash=digest,
        completed_at=_utc_now_iso() if terminal else None,
        error=str(error)[:1000],
        result_summary=(result_summary or (str(result)[:500] if result is not None else "")),
    )


def upsert_checkpoint(checkpoints: List[StepCheckpoint], checkpoint: StepCheckpoint) -> List[StepCheckpoint]:
    """Replace-or-append ``checkpoint`` keyed by ``step_id`` (order preserved)."""
    for idx, existing in enumerate(checkpoints):
        if existing.step_id == checkpoint.step_id:
            checkpoints[idx] = checkpoint
            return checkpoints
    checkpoints.append(checkpoint)
    return checkpoints


class DurableMissionStore(ABC):
    """Persistence contract for the mission queue + step checkpoints."""

    kind: str = "base"
    path: Optional[Path] = None
    safety_poll_seconds: float = DEFAULT_SAFETY_POLL_SECONDS

    # -- whole-queue state ---------------------------------------------------

    @abstractmethod
    def load_state(self, state_model: Any = None) -> Any:
        """Load the full queue state (fresh empty state when nothing stored)."""

    @abstractmethod
    def save_state(self, state: Any) -> None:
        """Atomically persist the full queue state."""

    async def load_state_async(self, state_model: Any = None) -> Any:
        return await asyncio.to_thread(self.load_state, state_model)

    async def save_state_async(self, state: Any) -> None:
        await asyncio.to_thread(self.save_state, state)

    # -- per-step checkpoints --------------------------------------------------

    def record_step_checkpoint(
        self,
        task_id: str,
        step_id: str,
        status: str = STEP_COMPLETED,
        *,
        result: Any = None,
        result_hash: str = "",
        error: str = "",
    ) -> StepCheckpoint:
        checkpoint = make_checkpoint(step_id, status, result=result, result_hash=result_hash, error=error)
        state = self.load_state()
        task = self._find_task(state, task_id)
        task.checkpoints = upsert_checkpoint(list(getattr(task, "checkpoints", []) or []), checkpoint)
        self.save_state(state)
        return checkpoint

    async def record_step_checkpoint_async(
        self,
        task_id: str,
        step_id: str,
        status: str = STEP_COMPLETED,
        *,
        result: Any = None,
        result_hash: str = "",
        error: str = "",
        conn: Any = None,
    ) -> StepCheckpoint:
        return await asyncio.to_thread(
            self.record_step_checkpoint, task_id, step_id, status, result=result,
            result_hash=result_hash, error=error,
        )

    def get_step_checkpoints(self, task_id: str) -> List[StepCheckpoint]:
        task = self._find_task(self.load_state(), task_id, strict=False)
        return list(getattr(task, "checkpoints", []) or []) if task is not None else []

    def get_completed_step_ids(self, task_id: str) -> List[str]:
        return [c.step_id for c in self.get_step_checkpoints(task_id) if c.status == STEP_COMPLETED]

    def is_step_completed(self, task_id: str, step_id: str) -> bool:
        return step_id in set(self.get_completed_step_ids(task_id))

    async def get_completed_step_ids_async(self, task_id: str) -> List[str]:
        return await asyncio.to_thread(self.get_completed_step_ids, task_id)

    # -- claiming / wakeup ------------------------------------------------------

    def claim_next_task_sync(self) -> Optional[str]:
        """Single-process claim: first QUEUED task -> RUNNING (persisted)."""
        state = self.load_state()
        for task in state.tasks:
            if task.state == "QUEUED":
                task.state = "RUNNING"
                task.updated_at = _utc_now_iso()
                task.history.append({"state": "RUNNING", "at": task.updated_at, "reason": "Claimed by worker."})
                self.save_state(state)
                return task.id
        return None

    async def claim_next_task(self, conn: Any = None) -> Optional[str]:
        return await asyncio.to_thread(self.claim_next_task_sync)

    async def wait_for_wakeup(self, timeout: Optional[float] = None) -> bool:
        """Sleep until notified or ``timeout`` elapses. True if notified."""
        await asyncio.sleep(self._resolve_timeout(timeout))
        return False

    @property
    def listener_active(self) -> bool:
        """True only while a live LISTEN subscription is actually held."""
        return False

    @property
    def listener_last_error(self) -> Optional[str]:
        """Most recent LISTEN failure for this store (None while healthy)."""
        return None

    async def start_listening(self, handler: Optional[Callable[[str, Any], Any]] = None) -> bool:
        """Start event listening when supported; default stores do not support it."""
        return False

    async def stop_listening(self) -> None:
        """Stop event listening when supported (default: no-op)."""
        return None

    async def notify_mission_event(self, conn: Any = None, task_id: str = "", payload: str = "") -> bool:
        return False

    # -- helpers ---------------------------------------------------------------

    def _resolve_timeout(self, timeout: Optional[float]) -> float:
        value = self.safety_poll_seconds if timeout is None else float(timeout)
        return max(0.0, value)

    @staticmethod
    def _find_task(state: Any, task_id: str, strict: bool = True) -> Any:
        for task in getattr(state, "tasks", []) or []:
            if task.id == task_id:
                return task
        if strict:
            raise KeyError(f"unknown mission task: {task_id}")
        return None

    @staticmethod
    def _resolve_state_model(state_model: Any = None) -> Any:
        if state_model is not None:
            return state_model
        from core.operator.mission_worker import WorkerQueueState

        return WorkerQueueState


class AtomicJsonMissionStore(DurableMissionStore):
    """Default backend: one atomic JSON document (tmp file + ``os.replace``)."""

    kind = "atomic_json"

    def __init__(self, path: Optional[str | Path] = None) -> None:
        self.path = Path(path).expanduser() if path else default_atomic_json_path()

    def load_state(self, state_model: Any = None) -> Any:
        model = self._resolve_state_model(state_model)
        if not self.path.is_file():
            return model()
        try:
            return model.model_validate_json(self.path.read_text(encoding="utf-8"))
        except Exception as exc:
            raise RuntimeError(
                f"Mission queue store is unreadable ({self.path}): {exc}. "
                "Refusing to overwrite durable state."
            ) from exc

    def save_state(self, state: Any) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp_path = self.path.with_suffix(self.path.suffix + ".tmp")
        tmp_path.write_text(state.model_dump_json(indent=2) + "\n", encoding="utf-8")
        os.replace(tmp_path, self.path)


def default_atomic_json_path() -> Path:
    explicit = os.getenv("AZARK_MISSION_QUEUE_PATH", "").strip()
    if explicit:
        return Path(explicit).expanduser()
    return Path.home() / ".local" / "share" / "azark-core" / "mission_queue.json"


# -- optional DBOS hook (degrades cleanly when the package is absent) --------


def dbos_available() -> bool:
    try:
        return importlib.util.find_spec("dbos") is not None
    except Exception:
        return False


DBOS_AVAILABLE = dbos_available()


def dbos_step(fn: Callable) -> Callable:
    """Wrap ``fn`` with DBOS memoization when available; identity otherwise."""
    if not DBOS_AVAILABLE:
        return fn
    try:
        from dbos import DBOS  # type: ignore

        step_decorator = getattr(DBOS, "step", None)
        return step_decorator(fn) if callable(step_decorator) else fn
    except Exception as exc:  # pragma: no cover - dbos not installed in tests
        logger.warning("DBOS step wrapping unavailable (%s); using plain callable.", exc)
        return fn


class PostgresMissionStore(DurableMissionStore):
    """Opt-in Postgres backend (asyncpg pool or injected connection/cursor).

    SQL is executed through duck-typed connections: an asyncpg connection
    (awaitable results) or a sync DB-API cursor (plain results, ``$n``
    placeholders translated to ``%s``) both work, which keeps offline mock
    tests free of any live database.
    """

    kind = "postgres"

    def __init__(
        self,
        dsn: Optional[str] = None,
        *,
        pool: Any = None,
        connection: Any = None,
        sync_connection_factory: Optional[Callable[[], Any]] = None,
        safety_poll_seconds: float = DEFAULT_SAFETY_POLL_SECONDS,
        env: Optional[Dict[str, str]] = None,
    ) -> None:
        source = os.environ if env is None else env
        self.dsn = dsn or _dsn_from_env(source)
        self.pool = pool
        self._connection = connection
        self._sync_connection_factory = sync_connection_factory
        self.safety_poll_seconds = float(safety_poll_seconds)
        self.path = None
        self.dbos_enabled = DBOS_AVAILABLE
        self._listener_conn: Any = None
        self._listener_ctx: Any = None
        self._listener_active_flag: bool = False
        self._listener_last_error: Optional[str] = None
        self._wakeup_event: Optional[asyncio.Event] = None

    # -- lifecycle -------------------------------------------------------------

    async def connect(self) -> bool:
        if self.pool is not None:
            return True
        if not self.dsn or asyncpg is None:
            logger.warning("PostgresMissionStore: no DSN/asyncpg; unavailable.")
            return False
        try:
            self.pool = await asyncpg.create_pool(dsn=self.dsn, min_size=1, max_size=5)
            async with self.pool.acquire() as conn:
                await self._await(conn.execute(SCHEMA_SQL))
            logger.info("Connected to PostgreSQL durable mission store.")
            return True
        except Exception as exc:
            logger.warning("Could not connect to PostgreSQL mission store: %s", exc)
            pool = self.pool
            self.pool = None
            if pool is not None:
                try:
                    await pool.close()
                except Exception:
                    pass
            return False

    async def disconnect(self) -> None:
        await self.stop_listening()
        if self.pool is not None:
            pool = self.pool
            self.pool = None
            await pool.close()

    async def ensure_schema(self, conn: Any = None) -> None:
        async with self._use_connection(conn) as resolved:
            await self._await(resolved.execute(SCHEMA_SQL))

    # -- whole-queue state (async) ----------------------------------------------

    async def load_state_async(self, state_model: Any = None, conn: Any = None) -> Any:
        model = self._resolve_state_model(state_model)
        async with self._use_connection(conn) as resolved:
            queue_row = await self._fetchrow(resolved, QUEUE_STATE_SELECT_SQL)
            queue_payload: Dict[str, Any] = _row_payload(_row_get(queue_row, "payload")) if queue_row else {}
            task_rows = await self._fetch(resolved, MISSION_SELECT_ALL_SQL) or []
            tasks = []
            for row in task_rows:
                payload = _row_payload(_row_get(row, "record_payload"))
                if payload:
                    tasks.append(self._task_from_payload(payload))
            checkpoint_rows = await self._fetch(resolved, CHECKPOINT_SELECT_ALL_SQL) or []
        self._overlay_checkpoints(tasks, checkpoint_rows)
        return model(
            paused=bool(queue_payload.get("paused", False)),
            heartbeat_at=queue_payload.get("heartbeat_at"),
            last_observer_tick_at=queue_payload.get("last_observer_tick_at"),
            observer_cycles=int(queue_payload.get("observer_cycles", 0) or 0),
            last_observer_error=str(queue_payload.get("last_observer_error", "") or ""),
            tasks=tasks,
        )

    async def save_state_async(self, state: Any, conn: Any = None, *, notify: bool = True) -> None:
        async with self._use_connection(conn) as resolved:
            await self._await(resolved.execute(SCHEMA_SQL))
            queue_payload = {
                "paused": state.paused,
                "heartbeat_at": state.heartbeat_at,
                "last_observer_tick_at": state.last_observer_tick_at,
                "observer_cycles": state.observer_cycles,
                "last_observer_error": state.last_observer_error,
            }
            await self._await(resolved.execute(QUEUE_STATE_UPSERT_SQL, _canonical_json(queue_payload)))
            for task in state.tasks:
                await self._upsert_task(resolved, task)
                for checkpoint in getattr(task, "checkpoints", []) or []:
                    await self._upsert_checkpoint_row(resolved, task.id, checkpoint)
            if notify:
                await self.notify_mission_event(resolved, payload="saved")

    async def upsert_mission(self, conn: Any, task: Any) -> None:
        await self._upsert_task(conn, task)

    # -- whole-queue state (sync façade for the worker's sync API) ---------------

    def load_state(self, state_model: Any = None) -> Any:
        cursor = self._sync_cursor()
        model = self._resolve_state_model(state_model)
        queue_row = self._sync_fetchone(cursor, QUEUE_STATE_SELECT_SQL, ())
        queue_payload: Dict[str, Any] = _row_payload(_row_get(queue_row, "payload")) if queue_row else {}
        tasks = [
            self._task_from_payload(_row_payload(_row_get(row, "record_payload")))
            for row in (self._sync_fetchall(cursor, MISSION_SELECT_ALL_SQL, ()) or [])
        ]
        tasks = [t for t in tasks if t is not None]
        self._overlay_checkpoints(tasks, self._sync_fetchall(cursor, CHECKPOINT_SELECT_ALL_SQL, ()) or [])
        return model(
            paused=bool(queue_payload.get("paused", False)),
            heartbeat_at=queue_payload.get("heartbeat_at"),
            last_observer_tick_at=queue_payload.get("last_observer_tick_at"),
            observer_cycles=int(queue_payload.get("observer_cycles", 0) or 0),
            last_observer_error=str(queue_payload.get("last_observer_error", "") or ""),
            tasks=tasks,
        )

    def save_state(self, state: Any) -> None:
        cursor = self._sync_cursor()
        queue_payload = {
            "paused": state.paused,
            "heartbeat_at": state.heartbeat_at,
            "last_observer_tick_at": state.last_observer_tick_at,
            "observer_cycles": state.observer_cycles,
            "last_observer_error": state.last_observer_error,
        }
        self._sync_execute(cursor, QUEUE_STATE_UPSERT_SQL, (_canonical_json(queue_payload),))
        for task in state.tasks:
            self._sync_execute(cursor, MISSION_UPSERT_SQL, self._mission_params(task))
            for checkpoint in getattr(task, "checkpoints", []) or []:
                self._sync_execute(cursor, CHECKPOINT_UPSERT_SQL, self._checkpoint_params(task.id, checkpoint))

    # -- checkpoints --------------------------------------------------------------

    async def record_step_checkpoint_async(
        self,
        task_id: str,
        step_id: str,
        status: str = STEP_COMPLETED,
        *,
        result: Any = None,
        result_hash: str = "",
        error: str = "",
        conn: Any = None,
    ) -> StepCheckpoint:
        checkpoint = make_checkpoint(step_id, status, result=result, result_hash=result_hash, error=error)
        async with self._use_connection(conn) as resolved:
            await self._upsert_checkpoint_row(resolved, task_id, checkpoint)
        return checkpoint

    async def load_checkpoints(self, conn: Any, task_id: str) -> List[StepCheckpoint]:
        rows = await self._fetch(conn, CHECKPOINT_SELECT_SQL, task_id) or []
        return [self._checkpoint_from_row(row) for row in rows]

    def record_step_checkpoint(
        self,
        task_id: str,
        step_id: str,
        status: str = STEP_COMPLETED,
        *,
        result: Any = None,
        result_hash: str = "",
        error: str = "",
    ) -> StepCheckpoint:
        cursor = self._sync_cursor()
        checkpoint = make_checkpoint(step_id, status, result=result, result_hash=result_hash, error=error)
        self._sync_execute(cursor, CHECKPOINT_UPSERT_SQL, self._checkpoint_params(task_id, checkpoint))
        return checkpoint

    def get_step_checkpoints(self, task_id: str) -> List[StepCheckpoint]:
        cursor = self._sync_cursor()
        rows = self._sync_fetchall(cursor, CHECKPOINT_SELECT_SQL, (task_id,)) or []
        return [self._checkpoint_from_row(row) for row in rows]

    # -- claiming / wakeup -----------------------------------------------------------

    async def claim_next_task(self, conn: Any = None) -> Optional[str]:
        """Atomically claim the oldest QUEUED mission (single CTE statement).

        The ``FOR UPDATE SKIP LOCKED`` selection and the transition to
        ``RUNNING`` happen inside one CTE + UPDATE ... RETURNING statement,
        so concurrent workers can never double-claim a mission.
        """
        async with self._use_connection(conn) as resolved:
            row = await self._fetchrow(resolved, CLAIM_NEXT_TASK_SQL, "RUNNING")
        if not row:
            return None
        task_id = str(_row_get(row, "task_id") or "")
        return task_id or None

    @property
    def listener_active(self) -> bool:
        return bool(self._listener_active_flag and self._listener_conn is not None)

    @property
    def listener_last_error(self) -> Optional[str]:
        return self._listener_last_error

    async def _register_listener(
        self,
        conn: Any,
        handler: Optional[Callable[[str, Any], Any]] = None,
    ) -> None:
        if self._wakeup_event is None:
            self._wakeup_event = asyncio.Event()

        def _on_notify(_conn: Any, _pid: Any, _channel: Any, payload: Any) -> None:
            if handler is not None:
                try:
                    handler(str(_channel), payload)
                except Exception as exc:  # listener callbacks must never crash the loop
                    logger.warning("mission event handler failed: %s", exc)
            if self._wakeup_event is not None:
                self._wakeup_event.set()

        add_listener = getattr(conn, "add_listener", None)
        if callable(add_listener):
            try:
                maybe = add_listener(MISSION_EVENTS_CHANNEL, _on_notify)
                if inspect.isawaitable(maybe):
                    await maybe
            except Exception as exc:
                logger.warning("LISTEN registration failed (%s); safety poll fallback.", exc)

    async def listen_for_events(
        self,
        conn: Any = None,
        *,
        timeout: Optional[float] = None,
        handler: Optional[Callable[[str, Any], Any]] = None,
    ) -> bool:
        """``LISTEN`` on ``azark_mission_events``; safety-poll on timeout.

        Returns True when a notification arrived, False on timeout (caller
        then falls back to the slow safety poll). Works with asyncpg
        listeners (``add_listener``) and plain/mock connections.
        """
        owns_listener = conn is None and self._connection is None
        async with self._use_connection(conn) as resolved:
            await self._await(resolved.execute(build_listen_sql()))
            self._wakeup_event = asyncio.Event()
            await self._register_listener(resolved, handler)
            try:
                await asyncio.wait_for(
                    self._wakeup_event.wait(), timeout=self._resolve_timeout(timeout)
                )
                return True
            except asyncio.TimeoutError:
                return False
            finally:
                if owns_listener:
                    try:
                        await self._await(resolved.execute(build_unlisten_sql()))
                    except Exception:
                        pass

    async def start_listening(self, handler: Optional[Callable[[str, Any], Any]] = None) -> bool:
        """Attach a dedicated pooled connection and LISTEN (best effort).

        Returns True only when LISTEN was actually issued on a live
        connection; any failure leaves ``listener_active`` False so callers
        fall back to safety polling instead of claiming event-driven mode.
        Safe to call repeatedly (reconnects after a previous stop/failure).
        """
        if self.listener_active:
            return True
        await self.stop_listening()
        try:
            if self.pool is None and self._connection is None and not await self.connect():
                self._listener_last_error = "connect failed; safety polling fallback"
                return False
            if self.pool is not None:
                acquire = self.pool.acquire()
                if hasattr(acquire, "__aenter__"):
                    self._listener_ctx = acquire
                    self._listener_conn = await acquire.__aenter__()
                elif inspect.isawaitable(acquire):
                    self._listener_conn = await acquire
                else:
                    self._listener_conn = acquire
            else:
                self._listener_conn = self._connection
            if self._listener_conn is None:
                self._listener_last_error = "no listener connection available; safety polling fallback"
                return False
            if self._wakeup_event is None:
                self._wakeup_event = asyncio.Event()
            await self._await(self._listener_conn.execute(build_listen_sql()))
            await self._register_listener(self._listener_conn, handler)
        except Exception as exc:
            logger.warning("PostgreSQL LISTEN unavailable (%s); safety polling fallback.", exc)
            self._listener_last_error = f"{type(exc).__name__}: {exc}"[:500]
            await self.stop_listening()
            return False
        self._listener_active_flag = True
        self._listener_last_error = None
        return True

    async def stop_listening(self) -> None:
        """UNLISTEN and release the dedicated listener connection (idempotent)."""
        conn = self._listener_conn
        ctx = self._listener_ctx
        self._listener_conn = None
        self._listener_ctx = None
        self._listener_active_flag = False
        if conn is not None:
            try:
                await self._await(conn.execute(build_unlisten_sql()))
            except Exception:
                pass
        if ctx is not None and hasattr(ctx, "__aexit__"):
            try:
                await ctx.__aexit__(None, None, None)
            except Exception:
                pass
        elif conn is not None and self.pool is not None:
            release = getattr(self.pool, "release", None)
            if callable(release):
                try:
                    maybe = release(conn)
                    if inspect.isawaitable(maybe):
                        await maybe
                except Exception:
                    pass

    async def wait_for_wakeup(self, timeout: Optional[float] = None) -> bool:
        resolved_timeout = self._resolve_timeout(timeout)
        if self._wakeup_event is not None and self._listener_conn is not None:
            self._wakeup_event.clear()
            try:
                await asyncio.wait_for(self._wakeup_event.wait(), timeout=resolved_timeout)
                return True
            except asyncio.TimeoutError:
                return False
        if self._listener_conn is not None:
            return await self.listen_for_events(self._listener_conn, timeout=resolved_timeout)
        await asyncio.sleep(resolved_timeout)
        return False

    async def notify_mission_event(
        self, conn: Any = None, task_id: str = "", payload: str = ""
    ) -> bool:
        if conn is None and self._connection is None and self.pool is None:
            return False
        body = payload or _canonical_json({"task_id": task_id, "at": _utc_now_iso()})
        async with self._use_connection(conn) as resolved:
            await self._await(resolved.execute(NOTIFY_SQL, MISSION_EVENTS_CHANNEL, body))
        return True

    # -- internal helpers -------------------------------------------------------------

    @asynccontextmanager
    async def _use_connection(self, conn: Any = None) -> AsyncIterator[Any]:
        """Borrow a caller/dedicated connection or acquire-and-release from the pool.

        Guarantees pooled connections are returned on both success and
        exceptions, while never releasing a caller-supplied or dedicated
        listener connection.
        """
        if conn is not None:
            yield conn
            return
        if self._connection is not None:
            yield self._connection
            return
        if self.pool is None:
            raise RuntimeError(
                "PostgresMissionStore has no connection: pass conn, inject a pool, "
                "or call connect() with AZARK_DURABLE_STORE=postgres + DATABASE_URL."
            )
        acquire = self.pool.acquire()
        if hasattr(acquire, "__aenter__") and hasattr(acquire, "__aexit__"):
            async with acquire as acquired:
                yield acquired
            return
        acquired = await self._await(acquire)
        try:
            yield acquired
        finally:
            release = getattr(self.pool, "release", None)
            if callable(release):
                try:
                    await self._await(release(acquired))
                except Exception:
                    logger.warning(
                        "Failed to release PostgreSQL pooled connection.",
                        exc_info=True,
                    )

    @staticmethod
    async def _await(value: Any) -> Any:
        return await value if inspect.isawaitable(value) else value

    async def _fetchrow(self, conn: Any, sql: str, *params: Any) -> Any:
        fetchrow = getattr(conn, "fetchrow", None)
        if callable(fetchrow):
            return await self._await(fetchrow(sql, *params))
        cursor = self._cursor_of(conn)
        self._sync_execute(cursor, sql, params)
        return self._sync_fetchone(cursor, "", ())

    async def _fetch(self, conn: Any, sql: str, *params: Any) -> List[Any]:
        fetch = getattr(conn, "fetch", None)
        if callable(fetch):
            return list(await self._await(fetch(sql, *params)) or [])
        cursor = self._cursor_of(conn)
        return self._sync_fetchall(cursor, sql, params)

    async def _upsert_task(self, conn: Any, task: Any) -> None:
        await self._await(conn.execute(MISSION_UPSERT_SQL, *self._mission_params(task)))

    async def _upsert_checkpoint_row(self, conn: Any, task_id: str, checkpoint: StepCheckpoint) -> None:
        await self._await(conn.execute(CHECKPOINT_UPSERT_SQL, *self._checkpoint_params(task_id, checkpoint)))

    @staticmethod
    def _mission_params(task: Any) -> Tuple[Any, ...]:
        created = getattr(task, "created_at", "") or _utc_now_iso()
        try:
            created_dt = datetime.fromisoformat(str(created))
        except ValueError:
            created_dt = datetime.now(timezone.utc)
        updated = getattr(task, "updated_at", "") or _utc_now_iso()
        try:
            updated_dt = datetime.fromisoformat(str(updated))
        except ValueError:
            updated_dt = created_dt
        payload = task.model_dump(mode="json") if hasattr(task, "model_dump") else _canonical_json(task)
        return (task.id, task.state, created_dt, updated_dt, _canonical_json(payload))

    @staticmethod
    def _checkpoint_params(task_id: str, checkpoint: StepCheckpoint) -> Tuple[Any, ...]:
        completed_dt = None
        if checkpoint.completed_at:
            try:
                completed_dt = datetime.fromisoformat(checkpoint.completed_at)
            except ValueError:
                completed_dt = None
        payload = _canonical_json(
            {"result_summary": checkpoint.result_summary, "error": checkpoint.error,
             "started_at": checkpoint.started_at, "metadata": checkpoint.metadata}
        )
        return (task_id, checkpoint.step_id, checkpoint.status, checkpoint.result_hash, completed_dt, payload)

    @staticmethod
    def _checkpoint_from_row(row: Any) -> StepCheckpoint:
        payload = _row_payload(_row_get(row, "result_payload"))
        completed = _row_get(row, "completed_at")
        completed_at = completed.isoformat() if hasattr(completed, "isoformat") else (str(completed) if completed else None)
        return StepCheckpoint(
            step_id=str(_row_get(row, "step_id") or ""),
            status=str(_row_get(row, "status") or STEP_COMPLETED),
            result_hash=str(_row_get(row, "result_hash") or ""),
            completed_at=completed_at,
            started_at=payload.get("started_at"),
            error=str(payload.get("error", "") or ""),
            result_summary=str(payload.get("result_summary", "") or ""),
            metadata=dict(payload.get("metadata") or {}),
        )

    @staticmethod
    def _overlay_checkpoints(tasks: List[Any], checkpoint_rows: Sequence[Any]) -> None:
        by_task: Dict[str, List[StepCheckpoint]] = {}
        for row in checkpoint_rows or []:
            task_id = str(_row_get(row, "task_id") or "")
            if task_id:
                by_task.setdefault(task_id, []).append(PostgresMissionStore._checkpoint_from_row(row))
        for task in tasks:
            rows = by_task.get(task.id)
            if rows:
                merged = list(getattr(task, "checkpoints", []) or [])
                for checkpoint in rows:
                    merged = upsert_checkpoint(merged, checkpoint)
                task.checkpoints = merged

    @staticmethod
    def _task_from_payload(payload: Dict[str, Any]) -> Any:
        if not payload or "spec" not in payload:
            return None
        from core.operator.mission_worker import WorkerTaskRecord

        return WorkerTaskRecord.model_validate(payload)

    # -- sync DB-API helpers ------------------------------------------------------------

    def _sync_cursor(self) -> Any:
        if self._sync_connection_factory is not None:
            conn = self._sync_connection_factory()
            if hasattr(conn, "cursor"):
                return conn.cursor()
            return conn
        if self._connection is not None and hasattr(self._connection, "cursor"):
            return self._connection.cursor()
        if self._connection is not None and hasattr(self._connection, "execute"):
            return self._connection
        raise RuntimeError(
            "PostgresMissionStore sync API requires sync_connection_factory or a "
            "DB-API connection; use the async API with asyncpg otherwise."
        )

    def _cursor_of(self, conn: Any) -> Any:
        if hasattr(conn, "cursor"):
            cursor = conn.cursor()
            return cursor() if callable(cursor) and not hasattr(cursor, "execute") else cursor
        return conn

    @staticmethod
    def _sync_sql(sql: str) -> str:
        return re.sub(r"\$\d+", "%s", sql)

    def _sync_execute(self, cursor: Any, sql: str, params: Sequence[Any] = ()) -> None:
        cursor.execute(self._sync_sql(sql), tuple(params))

    def _sync_fetchone(self, cursor: Any, sql: str, params: Sequence[Any]) -> Any:
        if sql:
            self._sync_execute(cursor, sql, params)
        fetchone = getattr(cursor, "fetchone", None)
        return fetchone() if callable(fetchone) else None

    def _sync_fetchall(self, cursor: Any, sql: str, params: Sequence[Any]) -> List[Any]:
        if sql:
            self._sync_execute(cursor, sql, params)
        fetchall = getattr(cursor, "fetchall", None)
        return list(fetchall() or []) if callable(fetchall) else []


def _row_get(row: Any, key: str) -> Any:
    if row is None:
        return None
    try:
        value = row[key]
    except Exception:
        value = getattr(row, key, None)
    return value


def _row_payload(raw: Any) -> Dict[str, Any]:
    if raw is None:
        return {}
    if isinstance(raw, dict):
        return raw
    if isinstance(raw, str):
        try:
            parsed = json.loads(raw)
            return parsed if isinstance(parsed, dict) else {}
        except ValueError:
            return {}
    return {}


def _dsn_from_postgres_parts(env: Dict[str, str]) -> str:
    """Builds a DSN from discrete POSTGRES_* parts when no URL var is set."""
    from urllib.parse import quote

    host = str(env.get("POSTGRES_HOST") or env.get("AZARK_POSTGRES_HOST") or "").strip()
    database = str(
        env.get("POSTGRES_DB") or env.get("POSTGRES_DATABASE") or env.get("AZARK_POSTGRES_DB") or ""
    ).strip()
    if not host or not database or "://" in host:
        return ""
    raw_port = str(env.get("POSTGRES_PORT") or env.get("AZARK_POSTGRES_PORT") or "5432").strip()
    port = int(raw_port) if raw_port.isdigit() else 5432
    user = str(env.get("POSTGRES_USER") or env.get("AZARK_POSTGRES_USER") or "postgres").strip()
    password = str(env.get("POSTGRES_PASSWORD") or env.get("AZARK_POSTGRES_PASSWORD") or "")
    authority = quote(user, safe="")
    if password:
        authority += ":" + quote(password, safe="")
    return f"postgresql://{authority}@{host}:{port}/{quote(database, safe='')}"


def resolve_postgres_dsn(env: Optional[Dict[str, str]] = None) -> str:
    """Resolves the configured Postgres DSN from any supported variable.

    Priority: AZARK_POSTGRES_DSN, DATABASE_URL, AZARK_DATABASE_URL,
    POSTGRES_URL, AZARK_POSTGRES_URL, then discrete POSTGRES_* parts.
    """
    return _dsn_from_env(os.environ if env is None else env)


def _dsn_from_env(env: Dict[str, str]) -> str:
    for name in (
        "AZARK_POSTGRES_DSN",
        "DATABASE_URL",
        "AZARK_DATABASE_URL",
        "POSTGRES_URL",
        "AZARK_POSTGRES_URL",
    ):
        value = str(env.get(name, "") or "").strip()
        if value:
            return value
    return _dsn_from_postgres_parts(env)


def postgres_enabled_from_env(env: Optional[Dict[str, str]] = None) -> bool:
    """True when Postgres is explicitly configured for the durable store.

    ``AZARK_DURABLE_STORE=postgres`` opts in (any other explicit value opts
    out). When the flag is unset, an explicit ``AZARK_POSTGRES_DSN`` alone
    also opts in -- a dedicated DSN variable is unambiguous operator intent,
    unlike the widely-shared POSTGRES_URL/discrete parts.
    """
    source = os.environ if env is None else env
    flag = str(source.get("AZARK_DURABLE_STORE", "") or "").strip().lower()
    if flag:
        return flag == "postgres"
    return bool(str(source.get("AZARK_POSTGRES_DSN", "") or "").strip())


def create_durable_store(
    queue_path: Optional[str | Path] = None,
    *,
    env: Optional[Dict[str, str]] = None,
    safety_poll_seconds: float = DEFAULT_SAFETY_POLL_SECONDS,
) -> DurableMissionStore:
    """Factory: Postgres only when explicitly opted in *and* configured.

    Any other configuration (including offline tests) yields the
    backward-compatible ``AtomicJsonMissionStore``.
    """
    source = os.environ if env is None else env
    if postgres_enabled_from_env(source):
        dsn = _dsn_from_env(source)
        if dsn:
            return PostgresMissionStore(dsn=dsn, safety_poll_seconds=safety_poll_seconds, env=source)
        logger.warning(
            "AZARK_DURABLE_STORE=postgres but no Postgres DSN configured "
            "(AZARK_POSTGRES_DSN/DATABASE_URL/POSTGRES_URL/POSTGRES_* parts); "
            "falling back to AtomicJsonMissionStore."
        )
    return AtomicJsonMissionStore(queue_path)


# Friendly aliases (factory naming used across the codebase).
build_durable_store = create_durable_store
durable_store_from_env = create_durable_store


__all__ = [
    "MISSION_EVENTS_CHANNEL",
    "DEFAULT_SAFETY_POLL_SECONDS",
    "STEP_COMPLETED",
    "STEP_FAILED",
    "STEP_RUNNING",
    "STEP_PENDING",
    "SCHEMA_SQL",
    "CLAIM_NEXT_TASK_SQL",
    "CHECKPOINT_UPSERT_SQL",
    "CHECKPOINT_SELECT_SQL",
    "LISTEN_SQL",
    "UNLISTEN_SQL",
    "NOTIFY_SQL",
    "build_claim_next_sql",
    "build_listen_sql",
    "build_unlisten_sql",
    "build_notify_sql",
    "StepCheckpoint",
    "make_checkpoint",
    "compute_result_hash",
    "upsert_checkpoint",
    "DurableMissionStore",
    "AtomicJsonMissionStore",
    "PostgresMissionStore",
    "default_atomic_json_path",
    "postgres_enabled_from_env",
    "resolve_postgres_dsn",
    "create_durable_store",
    "build_durable_store",
    "durable_store_from_env",
    "dbos_available",
    "DBOS_AVAILABLE",
    "dbos_step",
]
