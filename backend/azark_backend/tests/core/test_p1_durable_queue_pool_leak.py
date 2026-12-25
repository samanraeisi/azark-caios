"""Cross-platform offline regression tests for PostgresMissionStore pool lifecycle.

Ensures ``PostgresMissionStore`` always releases pooled connections back to
``asyncpg``-shaped (and plain coroutine-based) pools on both success and
exception paths, never confuses dedicated ``LISTEN/NOTIFY`` connections with
pooled query connections, and closes cleanly with zero leaked connections.
"""

from __future__ import annotations

import asyncio
import json
from typing import Any, Dict, List, Optional

import pytest

from core.operator.durable_queue import (
    CHECKPOINT_SELECT_ALL_SQL,
    CLAIM_NEXT_TASK_SQL,
    MISSION_EVENTS_CHANNEL,
    MISSION_SELECT_ALL_SQL,
    QUEUE_STATE_SELECT_SQL,
    STEP_COMPLETED,
    STEP_FAILED,
    PostgresMissionStore,
)
from core.operator.mission_runner import MissionSpec
from core.operator.mission_worker import WorkerQueueState, WorkerTaskRecord


class _InMemoryConn:
    def __init__(self, conn_id: int, state: Dict[str, Any]) -> None:
        self.conn_id = conn_id
        self._state = state
        self.listeners: Dict[str, List[Any]] = {}

    async def execute(self, sql: str, *params: Any) -> str:
        self._state["exec_count"] += 1
        fail_match = self._state.get("fail_on_sql")
        if fail_match and fail_match in sql:
            raise RuntimeError(f"injected DB error on {fail_match}")
        if "INSERT INTO azark_mission_queue_state" in sql and params:
            self._state["queue_payload"] = params[0]
        elif "INSERT INTO azark_missions" in sql and len(params) >= 5:
            task_id, task_state, _created, _updated, payload = params[:5]
            self._state["tasks"][task_id] = {
                "task_id": task_id,
                "state": task_state,
                "record_payload": payload,
            }
        elif "INSERT INTO azark_mission_checkpoints" in sql and len(params) >= 6:
            task_id, step_id, status, result_hash, completed_at, payload = params[:6]
            self._state["checkpoints"][(task_id, step_id)] = {
                "task_id": task_id,
                "step_id": step_id,
                "status": status,
                "result_hash": result_hash,
                "completed_at": completed_at,
                "result_payload": payload,
            }
        return "OK"

    async def fetchrow(self, sql: str, *params: Any) -> Optional[Dict[str, Any]]:
        fail_match = self._state.get("fail_on_sql")
        if fail_match and fail_match in sql:
            raise RuntimeError(f"injected DB error on {fail_match}")
        if sql == QUEUE_STATE_SELECT_SQL:
            payload = self._state.get("queue_payload")
            return {"payload": payload} if payload is not None else None
        if sql == CLAIM_NEXT_TASK_SQL:
            for row in self._state["tasks"].values():
                if row["state"] == "QUEUED":
                    new_state = str(params[0]) if params else "RUNNING"
                    row["state"] = new_state
                    payload_obj = json.loads(row["record_payload"])
                    payload_obj["state"] = new_state
                    row["record_payload"] = json.dumps(payload_obj)
                    return {"task_id": row["task_id"], "record_payload": row["record_payload"]}
            return None
        return None

    async def fetch(self, sql: str, *params: Any) -> List[Dict[str, Any]]:
        fail_match = self._state.get("fail_on_sql")
        if fail_match and fail_match in sql:
            raise RuntimeError(f"injected DB error on {fail_match}")
        if sql == MISSION_SELECT_ALL_SQL:
            return list(self._state["tasks"].values())
        if sql == CHECKPOINT_SELECT_ALL_SQL:
            return list(self._state["checkpoints"].values())
        return []

    def add_listener(self, channel: str, callback: Any) -> None:
        self.listeners.setdefault(channel, []).append(callback)


class _BoundedAcquireCtx:
    """Asyncpg-shaped acquire context manager (supports async with + await)."""

    def __init__(self, pool: "_BoundedPool") -> None:
        self._pool = pool
        self._conn: Optional[_InMemoryConn] = None

    async def __aenter__(self) -> _InMemoryConn:
        self._conn = await self._pool._checkout()
        return self._conn

    async def __aexit__(self, _exc_type: Any, _exc: Any, _tb: Any) -> bool:
        if self._conn is not None:
            await self._pool.release(self._conn)
            self._conn = None
        return False

    def __await__(self):
        return self._pool._checkout().__await__()


class _BoundedPool:
    """Bounded in-memory pool that tracks leaks and hangs close() on leaks."""

    def __init__(self, max_size: int = 2, *, use_context_manager: bool = True) -> None:
        self.max_size = max_size
        self.use_context_manager = use_context_manager
        self.state: Dict[str, Any] = {
            "exec_count": 0,
            "fail_on_sql": None,
            "queue_payload": json.dumps({"paused": False}),
            "tasks": {},
            "checkpoints": {},
        }
        self._available: asyncio.Queue[_InMemoryConn] = asyncio.Queue()
        for idx in range(max_size):
            self._available.put_nowait(_InMemoryConn(idx, self.state))
        self.in_use: set[int] = set()
        self.acquire_count = 0
        self.release_count = 0
        self.max_in_use = 0
        self.closed = False

    async def _checkout(self) -> _InMemoryConn:
        if self.closed:
            raise RuntimeError("pool is closed")
        conn = await asyncio.wait_for(self._available.get(), timeout=1.0)
        self.in_use.add(conn.conn_id)
        self.acquire_count += 1
        self.max_in_use = max(self.max_in_use, len(self.in_use))
        return conn

    def acquire(self) -> Any:
        if self.use_context_manager:
            return _BoundedAcquireCtx(self)
        return self._checkout()

    async def release(self, conn: _InMemoryConn) -> None:
        if conn.conn_id in self.in_use:
            self.in_use.remove(conn.conn_id)
            self.release_count += 1
            self._available.put_nowait(conn)

    async def close(self) -> None:
        # Mirror asyncpg Pool.close(): wait until all checked-out connections return.
        while self.in_use:
            await asyncio.sleep(0.01)
        self.closed = True


def _make_task(task_id: str) -> WorkerTaskRecord:
    return WorkerTaskRecord(
        id=task_id,
        spec=MissionSpec(
            goal=f"pool leak check {task_id}",
            target_file=f"{task_id}.py",
            dry_run=True,
        ),
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("use_context_manager", [True, False])
async def test_postgres_store_releases_connections_across_operations_and_errors(
    use_context_manager: bool,
) -> None:
    pool = _BoundedPool(max_size=2, use_context_manager=use_context_manager)
    store = PostgresMissionStore(
        dsn="postgresql://user:pass@127.0.0.1:15432/azark_db", pool=pool
    )

    # 30+ sequential lifecycle operations on a max_size=2 pool.
    for i in range(6):
        await store.ensure_schema()
        task = _make_task(f"seq-{i}")
        state = await store.load_state_async(WorkerQueueState)
        state.tasks.append(task)
        await store.save_state_async(state)
        claimed = await store.claim_next_task()
        assert claimed == task.id
        await store.record_step_checkpoint_async(
            task.id, "step-1", STEP_COMPLETED, result={"i": i}
        )
        await store.record_step_checkpoint_async(
            task.id, "step-2", STEP_FAILED, error="transient"
        )
        assert await store.notify_mission_event(task_id=task.id, payload="ping") is True
        assert pool.in_use == set()

    # Exception paths must release pooled connections back immediately.
    for failing_sql in (
        "SELECT payload FROM azark_mission_queue_state",
        "INSERT INTO azark_mission_checkpoints",
        "FOR UPDATE SKIP LOCKED",
        "pg_notify",
    ):
        pool.state["fail_on_sql"] = failing_sql
        with pytest.raises(RuntimeError, match="injected DB error"):
            if "queue_state" in failing_sql:
                await store.load_state_async(WorkerQueueState)
            elif "checkpoints" in failing_sql:
                await store.record_step_checkpoint_async("seq-0", "err", STEP_FAILED)
            elif "SKIP LOCKED" in failing_sql:
                await store.claim_next_task()
            else:
                await store.notify_mission_event(task_id="seq-0", payload="err")
        assert pool.in_use == set(), f"leaked connection on failure in {failing_sql}"

    pool.state["fail_on_sql"] = None

    # Concurrent operations must also return every connection without exhausting max_size=2.
    await asyncio.gather(
        *(store.load_state_async(WorkerQueueState) for _ in range(12)),
        *(store.notify_mission_event(task_id=f"c-{i}", payload="ok") for i in range(12)),
    )
    assert pool.in_use == set()
    assert pool.acquire_count == pool.release_count
    assert pool.max_in_use <= 2

    # disconnect() must finish immediately with zero leaks.
    await asyncio.wait_for(store.disconnect(), timeout=1.0)
    assert pool.closed is True
    assert pool.in_use == set()
    assert store.pool is None


@pytest.mark.asyncio
async def test_postgres_store_listener_and_queries_never_exhaust_or_hang() -> None:
    pool = _BoundedPool(max_size=2, use_context_manager=True)
    store = PostgresMissionStore(
        dsn="postgresql://user:pass@127.0.0.1:15432/azark_db", pool=pool
    )

    assert await store.start_listening() is True
    assert store.listener_active is True
    # Dedicated listener holds 1 of 2 connections; pooled queries share the remaining 1.
    assert len(pool.in_use) == 1

    for i in range(10):
        await store.ensure_schema()
        await store.load_state_async(WorkerQueueState)
        assert await store.notify_mission_event(task_id=f"l-{i}", payload="wake") is True
        # Only the dedicated listener connection remains held after each query.
        assert len(pool.in_use) == 1

    # Also test listen_for_events() with pooled connection (conn=None) releases on timeout.
    listener_conn = store._listener_conn
    assert listener_conn is not None
    assert MISSION_EVENTS_CHANNEL in listener_conn.listeners
    assert await store.listen_for_events(conn=None, timeout=0.01) is False
    assert len(pool.in_use) == 1

    # disconnect() must UNLISTEN/release dedicated listener first, then close pool cleanly.
    await asyncio.wait_for(store.disconnect(), timeout=1.0)
    assert store.listener_active is False
    assert pool.closed is True
    assert pool.in_use == set()
    assert pool.acquire_count == pool.release_count
