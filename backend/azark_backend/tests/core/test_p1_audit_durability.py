"""Offline P1 audit-remediation tests: worker store factory, LISTEN lifecycle,
and atomic Postgres claim (Audit 4.1 / 4.2 / 4.3).

Everything runs against in-memory recording seams — no live PostgreSQL,
desktop, or network is required. The fake connection simulates the database
side of ``FOR UPDATE SKIP LOCKED`` claiming (rows transition QUEUED ->
RUNNING exactly once, under a lock) so concurrent-claimer safety is exercised
deterministically.
"""

from __future__ import annotations

import argparse
import asyncio
import importlib.util
import json
from pathlib import Path
from typing import Any, Dict, List, Optional

import pytest

from core.operator.durable_queue import (
    CLAIM_NEXT_TASK_SQL,
    MISSION_EVENTS_CHANNEL,
    AtomicJsonMissionStore,
    PostgresMissionStore,
    build_claim_next_sql,
)
from core.operator.mission_worker import MissionWorker

BACKEND_ROOT = Path(__file__).resolve().parents[2]
FAKE_DSN = "postgresql://audit:secret@localhost:5432/azark_offline"


# -- recording seams ------------------------------------------------------------


class _RecordingConn:
    """asyncpg-shaped connection recording SQL and simulating row claims."""

    def __init__(self, task_ids=()) -> None:
        self.statements: List[tuple[str, tuple[Any, ...]]] = []
        self.listeners: List[tuple[str, Any]] = []
        self.fail_listen = False
        self.listening = False
        self.rows: Dict[str, str] = {tid: "QUEUED" for tid in task_ids}
        self._claim_lock: Optional[asyncio.Lock] = None

    async def execute(self, sql: str, *params: Any) -> str:
        self.statements.append((sql, params))
        stripped = sql.strip()
        if stripped.startswith("LISTEN"):
            if self.fail_listen:
                raise RuntimeError("connection lost")
            self.listening = True
        elif stripped.startswith("UNLISTEN"):
            self.listening = False
        return "OK"

    async def fetchrow(self, sql: str, *params: Any) -> Optional[Dict[str, Any]]:
        self.statements.append((sql, params))
        if "FOR UPDATE SKIP LOCKED" in sql:
            if self._claim_lock is None:
                self._claim_lock = asyncio.Lock()
            async with self._claim_lock:
                for task_id, state in self.rows.items():
                    if state == "QUEUED":
                        self.rows[task_id] = params[0] if params else "RUNNING"
                        return {"task_id": task_id, "record_payload": "{}"}
                return None
        return None

    async def fetch(self, sql: str, *params: Any) -> List[Any]:
        self.statements.append((sql, params))
        return []

    def add_listener(self, channel: str, callback: Any) -> None:
        self.listeners.append((channel, callback))

    def fire_notify(self, payload: str = "{}") -> None:
        for _channel, callback in list(self.listeners):
            callback(self, 1, MISSION_EVENTS_CHANNEL, payload)

    def sqls(self) -> List[str]:
        return [sql for sql, _params in self.statements]

    def listen_attempts(self) -> int:
        return sum(1 for sql in self.sqls() if sql.strip().startswith("LISTEN"))


class _PoolAcquire:
    """Awaitable + async-context-manager acquire stand-in (asyncpg-shaped)."""

    def __init__(self, conn: _RecordingConn) -> None:
        self._conn = conn

    async def __aenter__(self) -> _RecordingConn:
        return self._conn

    async def __aexit__(self, *exc: Any) -> bool:
        return False

    def __await__(self):
        async def _coro() -> _RecordingConn:
            return self._conn

        return _coro().__await__()


class _RecordingPool:
    def __init__(self, conn: _RecordingConn) -> None:
        self._conn = conn
        self.closed = False

    def acquire(self) -> _PoolAcquire:
        return _PoolAcquire(self._conn)

    async def release(self, conn: Any) -> None:
        return None

    async def close(self) -> None:
        self.closed = True


class _SyncStatusCursor:
    def execute(self, sql: str, params: Any = ()) -> None:
        return None

    def fetchone(self) -> None:
        return None

    def fetchall(self) -> List[Any]:
        return []


class _SyncStatusConn:
    def cursor(self) -> _SyncStatusCursor:
        return _SyncStatusCursor()


def _load_worker_script():
    path = BACKEND_ROOT / "scripts" / "run_24x7_worker.py"
    spec = importlib.util.spec_from_file_location("run_24x7_worker_under_test", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _postgres_store(conn: _RecordingConn, **kwargs) -> PostgresMissionStore:
    kwargs.setdefault("dsn", FAKE_DSN)
    return PostgresMissionStore(pool=_RecordingPool(conn), **kwargs)


# -- Audit 4.1: launcher must not bypass the durable store factory -------------


def test_script_without_queue_goes_through_store_factory(monkeypatch) -> None:
    script = _load_worker_script()
    conn = _RecordingConn()
    pg_store = _postgres_store(conn)
    factory_calls: list = []

    def fake_factory(*args, **kwargs):
        factory_calls.append((args, kwargs))
        return pg_store

    monkeypatch.setattr("core.operator.mission_worker.create_durable_store", fake_factory)
    monkeypatch.setenv("AZARK_DURABLE_STORE", "postgres")
    monkeypatch.setenv("DATABASE_URL", FAKE_DSN)

    worker = script._build_worker(
        argparse.Namespace(queue=None, poll_seconds=0.5, observer_seconds=5.0)
    )
    assert factory_calls, "omitting --queue must select via create_durable_store()"
    assert isinstance(worker.store, PostgresMissionStore)
    assert worker.store is pg_store
    assert worker.store_backend == "postgres"


def test_script_explicit_queue_selects_atomic_json_without_factory(
    monkeypatch, tmp_path: Path
) -> None:
    script = _load_worker_script()
    factory_calls: list = []
    monkeypatch.setattr(
        "core.operator.mission_worker.create_durable_store",
        lambda *a, **kw: factory_calls.append((a, kw)),
    )

    queue_file = tmp_path / "explicit_queue.json"
    worker = script._build_worker(
        argparse.Namespace(
            queue=str(queue_file), poll_seconds=0.5, observer_seconds=5.0
        )
    )
    assert factory_calls == []
    assert isinstance(worker.store, AtomicJsonMissionStore)
    assert worker.queue_path == queue_file
    assert worker.store_backend == "atomic_json"


def test_mission_worker_none_queue_selects_postgres_from_env(monkeypatch) -> None:
    monkeypatch.setenv("AZARK_DURABLE_STORE", "postgres")
    monkeypatch.setenv("DATABASE_URL", FAKE_DSN)
    worker = MissionWorker(queue_path=None)
    assert isinstance(worker.store, PostgresMissionStore)
    assert worker.store_backend == "postgres"
    assert worker.store.dsn == FAKE_DSN


def test_mission_worker_none_queue_falls_back_to_json_factory(
    monkeypatch, tmp_path: Path
) -> None:
    monkeypatch.delenv("AZARK_DURABLE_STORE", raising=False)
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.setenv("AZARK_MISSION_QUEUE_PATH", str(tmp_path / "queue.json"))
    worker = MissionWorker(queue_path=None)
    assert isinstance(worker.store, AtomicJsonMissionStore)
    assert worker.store_backend == "atomic_json"
    assert worker.queue_path == tmp_path / "queue.json"


def test_worker_status_surfaces_store_backend_and_listener_health(tmp_path: Path) -> None:
    sync_store = PostgresMissionStore(
        dsn=FAKE_DSN, sync_connection_factory=lambda: _SyncStatusConn()
    )
    pg_worker = MissionWorker(durable_store=sync_store)
    pg_status = pg_worker.status()
    assert pg_status["store_backend"] == "postgres"
    assert pg_status["listener_active"] is False
    assert pg_status["listener_last_error"] is None

    json_worker = MissionWorker(queue_path=tmp_path / "queue.json")
    json_status = json_worker.status()
    assert json_status["store_backend"] == "atomic_json"
    assert json_status["listener_active"] is False
    assert json_status["listener_last_error"] is None


def test_script_run_status_prints_store_backend_telemetry(
    monkeypatch, tmp_path: Path, capsys
) -> None:
    script = _load_worker_script()
    monkeypatch.delenv("AZARK_DURABLE_STORE", raising=False)
    monkeypatch.setenv("AZARK_MISSION_QUEUE_PATH", str(tmp_path / "queue.json"))
    args = argparse.Namespace(
        queue=None,
        poll_seconds=0.5,
        observer_seconds=5.0,
        enable=False,
        once=False,
        status=True,
    )
    assert asyncio.run(script._run(args)) == 0
    out = capsys.readouterr().out
    assert "store_backend=atomic_json" in out
    payload = json.loads(out[out.index("{") :])
    assert payload["store_backend"] == "atomic_json"
    assert payload["listener_active"] is False
    assert payload["listener_last_error"] is None


# -- Audit 4.2: LISTEN/NOTIFY supervision ---------------------------------------


@pytest.mark.asyncio
async def test_worker_starts_listener_and_wakes_before_safety_poll() -> None:
    conn = _RecordingConn()
    store = _postgres_store(conn)  # default 60s safety poll
    worker = MissionWorker(
        durable_store=store, observer_tick=lambda: None, poll_seconds=5.0
    )

    assert await worker._start_store_listener() is True
    assert worker.listener_active is True
    assert store.listener_active is True
    assert worker.listener_last_error is None
    assert conn.listen_attempts() == 1
    assert conn.listening is True

    # A NOTIFY wakes the wait immediately, long before the 60s safety poll.
    waiter = asyncio.create_task(worker._wait_for_next_wakeup(asyncio.Event()))
    await asyncio.sleep(0.05)
    conn.fire_notify('{"task_id":"wq-1"}')
    await asyncio.wait_for(waiter, timeout=2.0)

    await worker._stop_store_listener()
    assert worker.listener_active is False
    assert store.listener_active is False
    assert conn.listening is False
    assert any(sql.strip().startswith("UNLISTEN") for sql in conn.sqls())


@pytest.mark.asyncio
async def test_listener_failure_degrades_with_backoff_then_reconnects() -> None:
    conn = _RecordingConn()
    conn.fail_listen = True
    store = _postgres_store(conn)
    worker = MissionWorker(
        durable_store=store, observer_tick=lambda: None, poll_seconds=5.0
    )

    assert await worker._start_store_listener() is False
    assert worker.listener_active is False
    assert store.listener_active is False
    assert worker.listener_last_error is not None
    assert "connection lost" in worker.listener_last_error
    assert conn.listen_attempts() == 1

    # Backoff gate: an immediate retry must not hammer the dead connection.
    assert await worker._ensure_store_listener() is False
    assert conn.listen_attempts() == 1

    # Heal the backend and fast-forward past the backoff window.
    conn.fail_listen = False
    worker._listener_next_retry_at = 0.0
    assert await worker._ensure_store_listener() is True
    assert worker.listener_active is True
    assert worker.listener_last_error is None
    assert conn.listen_attempts() == 2

    await worker._stop_store_listener()
    assert worker.listener_active is False
    assert store.listener_active is False


@pytest.mark.asyncio
async def test_wakeup_failure_revokes_event_mode_until_reconnect() -> None:
    conn = _RecordingConn()
    store = _postgres_store(conn, safety_poll_seconds=0.05)
    worker = MissionWorker(
        durable_store=store, observer_tick=lambda: None, poll_seconds=0.05
    )
    assert await worker._start_store_listener() is True

    async def _boom(timeout=None):
        raise RuntimeError("listener conn died")

    store.wait_for_wakeup = _boom  # type: ignore[method-assign]
    await worker._wait_for_next_wakeup(asyncio.Event())

    # Worker supervision flag is authoritative even though the store still
    # believes its (stale) subscription flag is set.
    assert worker.listener_active is False
    assert store.listener_active is True
    assert worker.listener_last_error is not None
    assert "listener conn died" in worker.listener_last_error
    await worker._stop_store_listener()


@pytest.mark.asyncio
async def test_run_forever_starts_and_closes_listener_on_shutdown() -> None:
    conn = _RecordingConn()
    store = _postgres_store(conn, safety_poll_seconds=0.05)
    worker = MissionWorker(
        durable_store=store,
        observer_tick=lambda: None,
        poll_seconds=0.05,
        observer_interval_seconds=3600,
    )
    ticks = await worker.run_forever(max_ticks=2)
    assert ticks == 2
    assert conn.listen_attempts() >= 1
    assert any(sql.strip().startswith("UNLISTEN") for sql in conn.sqls())
    assert worker.listener_active is False
    assert store.listener_active is False


@pytest.mark.asyncio
async def test_run_forever_falls_back_to_safety_poll_when_listener_down() -> None:
    conn = _RecordingConn()
    conn.fail_listen = True
    store = _postgres_store(conn, safety_poll_seconds=0.05)
    worker = MissionWorker(
        durable_store=store,
        observer_tick=lambda: None,
        poll_seconds=0.05,
        observer_interval_seconds=3600,
    )
    # Loop still ticks via the safety poll — never claims event-driven mode.
    ticks = await worker.run_forever(max_ticks=1)
    assert ticks == 1
    assert worker.listener_active is False
    assert worker.listener_last_error is not None
    assert "connection lost" in worker.listener_last_error


# -- Audit 4.3: atomic claim ------------------------------------------------------


@pytest.mark.asyncio
async def test_claim_is_single_atomic_cte_statement() -> None:
    conn = _RecordingConn(task_ids=["wq-1", "wq-2"])
    store = PostgresMissionStore(dsn=FAKE_DSN, connection=conn)

    claimed = await store.claim_next_task()
    assert claimed == "wq-1"

    # Exactly one statement total: the CTE select + UPDATE ... RETURNING.
    assert len(conn.statements) == 1
    sql, params = conn.statements[0]
    assert params == ("RUNNING",)
    normalized = " ".join(sql.split())
    assert (
        "WITH next_task AS ( SELECT task_id FROM azark_missions "
        "WHERE state = 'QUEUED' ORDER BY created_at ASC LIMIT 1 "
        "FOR UPDATE SKIP LOCKED )"
    ) in normalized
    assert (
        "UPDATE azark_missions AS m SET state = $1, updated_at = now() "
        "FROM next_task WHERE m.task_id = next_task.task_id "
        "RETURNING m.task_id, m.record_payload"
    ) in normalized
    assert build_claim_next_sql() == CLAIM_NEXT_TASK_SQL
    assert conn.rows == {"wq-1": "RUNNING", "wq-2": "QUEUED"}


@pytest.mark.asyncio
async def test_concurrent_claimers_never_receive_same_task_twice() -> None:
    conn = _RecordingConn(task_ids=["wq-1", "wq-2"])
    store_a = PostgresMissionStore(dsn=FAKE_DSN, connection=conn)
    store_b = PostgresMissionStore(dsn=FAKE_DSN, connection=conn)

    results = await asyncio.gather(
        store_a.claim_next_task(),
        store_b.claim_next_task(),
        store_a.claim_next_task(),
        store_b.claim_next_task(),
    )
    claimed = [result for result in results if result is not None]
    assert sorted(claimed) == ["wq-1", "wq-2"]
    assert len(claimed) == len(set(claimed))
    assert results.count(None) == 2
    assert conn.rows == {"wq-1": "RUNNING", "wq-2": "RUNNING"}

    # One atomic statement per claim attempt; no separate SELECT/UPDATE pair.
    claim_sqls = [sql for sql in conn.sqls() if "FOR UPDATE SKIP LOCKED" in sql]
    assert len(claim_sqls) == 4
    assert len(conn.statements) == 4
    assert all(
        "UPDATE azark_missions" in sql and "RETURNING" in sql for sql in claim_sqls
    )


@pytest.mark.asyncio
async def test_claim_on_empty_queue_returns_none() -> None:
    conn = _RecordingConn()
    store = PostgresMissionStore(dsn=FAKE_DSN, connection=conn)
    assert await store.claim_next_task() is None
    assert len(conn.statements) == 1
