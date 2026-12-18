"""Offline tests for v1.2 durable step queue + zero-LLM OS event sensors.

All tests are 100% offline: no Docker/Postgres/journald required. Postgres SQL
is verified through mock connections, and OS sensors use injected runners,
fake clocks and ``tmp_path`` workspaces.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any, Dict, List, Optional

import pytest

from core.operator.durable_queue import (
    AtomicJsonMissionStore,
    CHECKPOINT_UPSERT_SQL,
    CLAIM_NEXT_TASK_SQL,
    DBOS_AVAILABLE,
    LISTEN_SQL,
    MISSION_EVENTS_CHANNEL,
    NOTIFY_SQL,
    PostgresMissionStore,
    STEP_COMPLETED,
    STEP_FAILED,
    create_durable_store,
    dbos_step,
)
from core.operator.mission_runner import MissionSpec
from core.operator.mission_worker import (
    STATE_COMPLETED,
    STATE_PENDING_APPROVAL,
    STATE_QUEUED,
    STATE_RUNNING,
    MissionWorker,
    StepApprovalRequired,
    WorkerQueueState,
)
from core.operator.os_sensors import (
    EventSensor,
    JournaldServiceSensor,
    SensorEvent,
    SensorHub,
    WorkspaceWatchSensor,
)


def _spec(goal: str = "Step mission.") -> MissionSpec:
    return MissionSpec(goal=goal, target_file="core/operator/example.py", pytest_targets=[])


class _NoopObserver:
    def __init__(self) -> None:
        self.calls = 0
        self.llm_calls = 0

    async def __call__(self) -> Dict[str, Any]:
        self.calls += 1
        return {"ok": True}


# -- 1. Step-level checkpoint memoization --------------------------------------


class _SimulatedCrash(BaseException):
    """Process-death style failure (not an ordinary step exception)."""


@pytest.mark.asyncio
async def test_step_checkpoint_memoization_resumes_at_exact_next_step(tmp_path: Path) -> None:
    queue_path = tmp_path / "mission_queue.json"
    counts = {"prepare": 0, "build": 0, "verify": 0}
    crash_once = {"armed": True}

    def prepare() -> str:
        counts["prepare"] += 1
        return "prepared"

    def build() -> str:
        counts["build"] += 1
        if crash_once["armed"]:
            crash_once["armed"] = False
            raise _SimulatedCrash("power loss mid-build")
        return "built"

    def verify() -> str:
        counts["verify"] += 1
        return "verified"

    steps = [("prepare", prepare), ("build", build), ("verify", verify)]

    worker = MissionWorker(queue_path=queue_path, observer_interval_seconds=3600)
    task = worker.enqueue(_spec())

    with pytest.raises(_SimulatedCrash):
        await worker.run_step_plan(task.id, steps)

    assert counts == {"prepare": 1, "build": 1, "verify": 0}
    # Durable RUNNING + checkpoint for the completed step survived the crash.
    crashed_state = AtomicJsonMissionStore(queue_path).load_state(WorkerQueueState)
    crashed_task = crashed_state.tasks[0]
    assert crashed_task.state == STATE_RUNNING
    assert [cp.step_id for cp in crashed_task.checkpoints if cp.status == STEP_COMPLETED] == ["prepare"]
    assert crashed_task.checkpoints[0].result_hash

    # Simulated restart: RUNNING recovers to QUEUED, completed steps are memoized.
    restarted = MissionWorker(queue_path=queue_path, observer_interval_seconds=3600)
    recovered = restarted.recover_incomplete(restarted.load_state())
    assert recovered == 1

    summary = await restarted.run_step_plan(task.id, steps)
    assert summary["state"] == STATE_COMPLETED
    assert counts == {"prepare": 1, "build": 2, "verify": 1}
    assert summary["skipped_steps"] == ["prepare"]
    assert summary["executed_steps"] == ["build", "verify"]

    loaded = restarted.get_task(task.id)
    assert loaded is not None
    assert loaded.state == STATE_COMPLETED
    assert all(cp.status == STEP_COMPLETED for cp in loaded.checkpoints)
    assert all(cp.result_hash for cp in loaded.checkpoints)
    assert all(cp.completed_at for cp in loaded.checkpoints)
    # Re-running an already-completed plan never re-executes anything.
    counts_before = dict(counts)
    again = await restarted.run_step_plan(task.id, steps)
    assert again["state"] == STATE_COMPLETED
    assert counts == counts_before


@pytest.mark.asyncio
async def test_failed_step_checkpoint_blocks_completion(tmp_path: Path) -> None:
    worker = MissionWorker(queue_path=tmp_path / "q.json", observer_interval_seconds=3600)
    task = worker.enqueue(_spec())
    calls = {"s1": 0, "s2": 0}

    def s1() -> str:
        calls["s1"] += 1
        return "one"

    def s2() -> str:
        calls["s2"] += 1
        raise RuntimeError("compile error")

    summary = await worker.run_step_plan(task.id, [("s1", s1), ("s2", s2)])
    assert summary["state"] == "FAILED"
    loaded = worker.get_task(task.id)
    assert loaded.state == "FAILED"
    assert calls == {"s1": 1, "s2": 1}
    by_id = {cp.step_id: cp for cp in loaded.checkpoints}
    assert by_id["s1"].status == STEP_COMPLETED
    assert by_id["s2"].status == STEP_FAILED
    assert "compile error" in by_id["s2"].error


# -- 2. PENDING_APPROVAL across restart + explicit owner resume ----------------


@pytest.mark.asyncio
async def test_pending_approval_step_state_persists_across_restart(tmp_path: Path) -> None:
    queue_path = tmp_path / "mission_queue.json"
    counts = {"prepare": 0, "approve": 0, "finalize": 0}
    approval = {"granted": False}

    def prepare() -> str:
        counts["prepare"] += 1
        return "workspace ready"

    def approve() -> str:
        counts["approve"] += 1
        if not approval["granted"]:
            raise StepApprovalRequired("PolicyGate requires Tier 2 owner approval.")
        return "approved-and-applied"

    def finalize() -> str:
        counts["finalize"] += 1
        return "tests green"

    steps = [("prepare", prepare), ("approve", approve), ("finalize", finalize)]
    observer_a = _NoopObserver()
    worker_a = MissionWorker(
        queue_path=queue_path,
        observer_tick=observer_a,
        observer_interval_seconds=0.0,
        step_plan_provider=lambda _spec: steps,
    )
    task = worker_a.enqueue(_spec("Multi-step approval mission."))

    first = await worker_a.tick_once()
    assert first["dispatched_task_id"] == task.id
    assert first["dispatched_state"] == STATE_PENDING_APPROVAL
    assert counts == {"prepare": 1, "approve": 1, "finalize": 0}

    # Fresh worker over the same durable store (restart during multi-day pause).
    observer_b = _NoopObserver()
    worker_b = MissionWorker(
        queue_path=queue_path,
        observer_tick=observer_b,
        observer_interval_seconds=0.0,
        step_plan_provider=lambda _spec: steps,
    )
    parked = worker_b.get_task(task.id)
    assert parked is not None
    assert parked.state == STATE_PENDING_APPROVAL
    assert [cp.step_id for cp in parked.checkpoints if cp.status == STEP_COMPLETED] == ["prepare"]
    approve_cp = next((cp for cp in parked.checkpoints if cp.step_id == "approve"), None)
    assert approve_cp is None or approve_cp.status != STEP_COMPLETED

    # Engine keeps ticking but never auto-resumes a pending approval task.
    idle = await worker_b.tick_once()
    assert idle["dispatched_task_id"] is None
    assert worker_b.get_task(task.id).state == STATE_PENDING_APPROVAL
    assert counts == {"prepare": 1, "approve": 1, "finalize": 0}

    # Explicit owner resume re-queues; execution resumes at the exact next step.
    resumed = worker_b.resume()
    assert resumed["requeued_task_ids"] == [task.id]
    assert worker_b.get_task(task.id).state == STATE_QUEUED

    approval["granted"] = True
    second = await worker_b.tick_once()
    assert second["dispatched_task_id"] == task.id
    assert second["dispatched_state"] == STATE_COMPLETED
    assert counts == {"prepare": 1, "approve": 2, "finalize": 1}

    done = worker_b.get_task(task.id)
    assert done.state == STATE_COMPLETED
    assert [cp.step_id for cp in done.checkpoints if cp.status == STEP_COMPLETED] == [
        "prepare", "approve", "finalize",
    ]


# -- 3. PostgresMissionStore SQL via mocks -------------------------------------


class _AsyncMockConn:
    """Duck-typed asyncpg-like connection recording executed SQL."""

    def __init__(self, *, rows: Optional[List[Dict[str, Any]]] = None, row: Optional[Dict[str, Any]] = None) -> None:
        self.statements: List[tuple[str, tuple[Any, ...]]] = []
        self.rows = rows or []
        self.row = row
        self.listeners: List[tuple[str, Any]] = []

    async def execute(self, sql: str, *params: Any) -> str:
        self.statements.append((sql, params))
        return "OK"

    async def fetchrow(self, sql: str, *params: Any) -> Optional[Dict[str, Any]]:
        self.statements.append((sql, params))
        return self.row

    async def fetch(self, sql: str, *params: Any) -> List[Dict[str, Any]]:
        self.statements.append((sql, params))
        return list(self.rows)

    def add_listener(self, channel: str, callback: Any) -> None:
        self.listeners.append((channel, callback))


class _SyncCursor:
    def __init__(self) -> None:
        self.statements: List[tuple[str, tuple[Any, ...]]] = []
        self.rows: List[Dict[str, Any]] = []
        self.row: Optional[Dict[str, Any]] = None

    def execute(self, sql: str, params: Any = ()) -> None:
        self.statements.append((sql, tuple(params)))

    def fetchone(self) -> Optional[Dict[str, Any]]:
        return self.row

    def fetchall(self) -> List[Dict[str, Any]]:
        return list(self.rows)


class _SyncConn:
    def __init__(self, cursor: _SyncCursor) -> None:
        self._cursor = cursor
        self.closed = False

    def cursor(self) -> _SyncCursor:
        return self._cursor


@pytest.mark.asyncio
async def test_postgres_store_sql_generation_uses_skip_locked_and_listen_notify() -> None:
    assert "FOR UPDATE SKIP LOCKED" in CLAIM_NEXT_TASK_SQL
    assert f"LISTEN {MISSION_EVENTS_CHANNEL}" == LISTEN_SQL
    assert "pg_notify" in NOTIFY_SQL
    assert "ON CONFLICT (task_id, step_id) DO UPDATE" in CHECKPOINT_UPSERT_SQL

    conn = _AsyncMockConn(row={"task_id": "wq-1", "record_payload": "{}"})
    store = PostgresMissionStore(dsn="postgresql://user:pass@localhost:5432/azark", connection=conn)

    claimed = await store.claim_next_task()
    assert claimed == "wq-1"
    sqls = [sql for sql, _params in conn.statements]
    assert any("FOR UPDATE SKIP LOCKED" in sql for sql in sqls)
    update_calls = [(sql, params) for sql, params in conn.statements if "UPDATE azark_missions" in sql]
    assert len(conn.statements) == 1 and update_calls and update_calls[0][1] == ("RUNNING",)

    conn.statements.clear()
    notified = await store.notify_mission_event(task_id="wq-1", payload='{"task_id":"wq-1"}')
    assert notified is True
    assert conn.statements[0][0] == NOTIFY_SQL
    assert conn.statements[0][1][0] == MISSION_EVENTS_CHANNEL

    conn.statements.clear()
    checkpoint = await store.record_step_checkpoint_async(
        "wq-1", "step-1", STEP_COMPLETED, result={"ok": True}
    )
    assert checkpoint.step_id == "step-1"
    assert checkpoint.result_hash
    assert checkpoint.completed_at
    assert conn.statements[0][0] == CHECKPOINT_UPSERT_SQL
    assert conn.statements[0][1][:3] == ("wq-1", "step-1", STEP_COMPLETED)

    # LISTEN registration + timeout fallback to the safety poll.
    conn.statements.clear()
    woke = await store.listen_for_events(conn, timeout=0.0)
    assert woke is False
    assert conn.statements[0][0] == f"LISTEN {MISSION_EVENTS_CHANNEL}"
    assert conn.listeners and conn.listeners[0][0] == MISSION_EVENTS_CHANNEL
    # Callback wakes the store even without a live Postgres server.
    store._wakeup_event = __import__("asyncio").Event()
    conn.listeners[-1][1](conn, 1, MISSION_EVENTS_CHANNEL, '{"task_id":"wq-1"}')
    assert store._wakeup_event.is_set()


@pytest.mark.asyncio
async def test_postgres_store_save_and_load_state_roundtrip_via_mocks() -> None:
    conn = _AsyncMockConn()
    conn.fetchrow = lambda sql, *p: (conn.statements.append((sql, p)), None)[1]  # type: ignore[assignment]
    conn.fetch = lambda sql, *p: (conn.statements.append((sql, p)), [])[1]  # type: ignore[assignment]
    # Restore async versions for load_state_async.
    async def _fetchrow(sql: str, *p: Any) -> None:
        conn.statements.append((sql, p))
        return None

    async def _fetch(sql: str, *p: Any) -> List[Any]:
        conn.statements.append((sql, p))
        return []

    conn.fetchrow = _fetchrow  # type: ignore[method-assign]
    conn.fetch = _fetch  # type: ignore[method-assign]

    store = PostgresMissionStore(dsn="postgresql://x/y", connection=conn)
    state = await store.load_state_async(WorkerQueueState)
    assert isinstance(state, WorkerQueueState)
    assert state.tasks == []

    worker = MissionWorker(queue_path=None, durable_store=store, observer_interval_seconds=3600)
    # Use enqueue path indirectly by saving artificial state through the store.
    from core.operator.mission_worker import WorkerTaskRecord

    record = WorkerTaskRecord(id="wq-pg-1", spec=_spec())
    state.tasks.append(record)
    conn.statements.clear()
    await store.save_state_async(state)
    executed = [sql for sql, _params in conn.statements]
    assert any("INSERT INTO azark_mission_queue_state" in sql for sql in executed)
    assert any("INSERT INTO azark_missions" in sql for sql in executed)
    assert any("pg_notify" in sql for sql in executed)
    assert worker.store.kind == "postgres"


def test_postgres_store_sync_dbapi_cursor_translates_placeholders() -> None:
    cursor = _SyncCursor()
    store = PostgresMissionStore(
        dsn="postgresql://x/y",
        sync_connection_factory=lambda: _SyncConn(cursor),
    )
    state = store.load_state(WorkerQueueState)
    assert isinstance(state, WorkerQueueState)
    assert any("FROM azark_mission_queue_state" in sql for sql, _ in cursor.statements)

    from core.operator.mission_worker import WorkerTaskRecord

    task = WorkerTaskRecord(id="wq-sync-1", spec=_spec())
    cursor.statements.clear()
    store.save_state(WorkerQueueState(tasks=[task]))
    assert all("%s" in sql or "$" not in sql for sql, _ in cursor.statements)
    mission_stmts = [(sql, p) for sql, p in cursor.statements if "INSERT INTO azark_missions" in sql]
    assert mission_stmts and mission_stmts[0][0].count("%s") == 5
    assert mission_stmts[0][1][0] == "wq-sync-1"

    checkpoint = store.record_step_checkpoint("wq-sync-1", "step-sync", STEP_COMPLETED, result="done")
    assert checkpoint.result_hash
    cp_stmts = [sql for sql, _ in cursor.statements if "azark_mission_checkpoints" in sql]
    assert cp_stmts


def test_durable_store_factory_is_opt_in_and_backward_compatible(tmp_path: Path) -> None:
    default_store = create_durable_store(tmp_path / "queue.json", env={})
    assert isinstance(default_store, AtomicJsonMissionStore)
    assert default_store.path == tmp_path / "queue.json"

    postgres_without_dsn = create_durable_store(
        tmp_path / "queue.json", env={"AZARK_DURABLE_STORE": "postgres"}
    )
    assert isinstance(postgres_without_dsn, AtomicJsonMissionStore)

    postgres_store = create_durable_store(
        None,
        env={
            "AZARK_DURABLE_STORE": "postgres",
            "DATABASE_URL": "postgresql://user:pass@localhost:5432/azark",
        },
    )
    assert isinstance(postgres_store, PostgresMissionStore)
    assert postgres_store.safety_poll_seconds == 60.0

    # DBOS is optional: when absent the decorator is a clean identity wrapper.
    def _fn() -> int:
        return 7

    wrapped = dbos_step(_fn)
    assert wrapped() == 7
    if not DBOS_AVAILABLE:
        assert wrapped is _fn


# -- 4. OS event sensors (zero-LLM, cooldown, cross-platform) -----------------


class _FakeSensor(EventSensor):
    name = "fake"

    def __init__(self, events: List[SensorEvent]) -> None:
        self.events = events
        self.calls = 0

    def collect(self) -> List[SensorEvent]:
        self.calls += 1
        return list(self.events)


class _Clock:
    def __init__(self, now: float = 1000.0) -> None:
        self.now = now

    def __call__(self) -> float:
        return self.now


@pytest.mark.asyncio
async def test_sensor_hub_idle_emits_zero_llm_calls_and_zero_observer_ticks(tmp_path: Path) -> None:
    clock = _Clock()
    workspace = tmp_path / "ws"
    workspace.mkdir()
    (workspace / "a.txt").write_text("hello", encoding="utf-8")

    journald = JournaldServiceSensor(runner=lambda _cmd: "")
    watch = WorkspaceWatchSensor(workspace, clock=clock)
    hub = SensorHub([journald, watch], cooldown_seconds=30.0, clock=clock)

    observer = _NoopObserver()
    first = hub.collect()  # baseline snapshot; no changes emitted
    assert journald.collect() == []
    assert first == []

    result = await hub.tick(observer_tick=observer)
    assert result["llm_calls"] == 0
    assert result["event_count"] == 0
    assert result["alert_count"] == 0
    assert result["observer_tick_ran"] is False
    assert observer.calls == 0
    assert observer.llm_calls == 0


@pytest.mark.asyncio
async def test_sensor_hub_cooldown_dedup_and_threshold_gate() -> None:
    clock = _Clock()
    critical = SensorEvent(
        source="journald", kind="oom_killed", severity="critical",
        message="OOMKilled", metadata={"dedup": "azark-worker:oom"},
    )
    info = SensorEvent(
        source="workspace_watch", kind="workspace_change", severity="info",
        message="modified: x", metadata={"dedup": "x:modified"},
    )
    sensor = _FakeSensor([critical, info])
    observer = _NoopObserver()
    hub = SensorHub([sensor], cooldown_seconds=60.0, clock=clock, observer_tick=observer)

    first = await hub.tick()
    assert first["event_count"] == 2
    assert first["alert_count"] == 1
    assert first["observer_tick_ran"] is True
    assert observer.calls == 1
    assert first["llm_calls"] == 0

    # Same events inside the cooldown window are deduplicated.
    clock.now += 10.0
    second = await hub.tick()
    assert second["event_count"] == 0
    assert second["alert_count"] == 0
    assert second["suppressed"] == 2
    assert second["observer_tick_ran"] is False
    assert observer.calls == 1  # no extra observer tick without new alerts

    # After cooldown elapses the events may fire again.
    clock.now += 61.0
    third = await hub.tick()
    assert third["event_count"] == 2
    assert third["observer_tick_ran"] is True
    assert observer.calls == 2

    # Info-only events never trigger the observer threshold.
    info_sensor = _FakeSensor([info])
    info_observer = _NoopObserver()
    info_hub = SensorHub([info_sensor], cooldown_seconds=0.0, clock=clock, observer_tick=info_observer)
    info_result = await info_hub.tick()
    assert info_result["event_count"] == 1
    assert info_result["observer_tick_ran"] is False
    assert info_observer.calls == 0


@pytest.mark.asyncio
async def test_journald_sensor_log_processing_and_noop_on_windows() -> None:
    lines = [
        json.dumps({"__CURSOR": "cur-1", "MESSAGE": "Out of memory: Killed process 42", "_SYSTEMD_UNIT": "python.service"}),
        json.dumps({"__CURSOR": "cur-2", "MESSAGE": "Failed to start azark-worker.service", "_SYSTEMD_UNIT": "azark-worker.service"}),
        json.dumps({"__CURSOR": "cur-3", "MESSAGE": "Failed to start nginx.service", "_SYSTEMD_UNIT": "nginx.service"}),
        json.dumps({"__CURSOR": "cur-4", "MESSAGE": "all good", "_SYSTEMD_UNIT": "azark-worker.service"}),
    ]
    commands: List[List[str]] = []

    def runner(cmd: List[str]) -> str:
        commands.append(list(cmd))
        return "\n".join(lines)

    sensor = JournaldServiceSensor(runner=runner, os_name="posix")
    assert sensor.available is True
    events = sensor.collect()
    kinds = sorted(e.kind for e in events)
    assert kinds == ["oom_killed", "unit_failed"]
    assert all(e.severity == "critical" for e in events)
    assert sensor.cursor == "cur-4"
    assert "azark-*.service" in commands[0]
    assert "--after-cursor" not in commands[0]

    sensor.collect()
    assert "--after-cursor" in commands[-1]
    assert "cur-4" in commands[-1]

    # Windows: clean no-op, runner is never invoked.
    invoked = {"count": 0}

    def _boom(_cmd: List[str]) -> str:
        invoked["count"] += 1
        raise AssertionError("journald must not run on Windows")

    win_sensor = JournaldServiceSensor(runner=_boom, os_name="nt")
    assert win_sensor.available is False
    assert win_sensor.collect() == []
    assert invoked["count"] == 0


@pytest.mark.asyncio
async def test_workspace_watch_sensor_mtime_fallback_debounce_and_bounds(tmp_path: Path) -> None:
    clock = _Clock()
    workspace = tmp_path / "ws"
    (workspace / ".git").mkdir(parents=True)
    (workspace / ".git" / "ignored").write_text("x", encoding="utf-8")
    target = workspace / "module.py"
    target.write_text("v1", encoding="utf-8")

    sensor = WorkspaceWatchSensor(workspace, debounce_seconds=5.0, clock=clock, max_files=50, max_events=2)
    assert sensor.backend == "mtime"
    assert sensor.collect() == []  # baseline only

    # Change inside debounce window: stays pending (emits nothing).
    newer = target.stat().st_mtime_ns + 1_000_000
    os.utime(target, ns=(newer, newer))
    assert sensor.collect() == []
    # Once the window elapses the coalesced change is emitted.
    clock.now += 10.0
    events = sensor.collect()
    assert [e.kind for e in events] == ["workspace_change"]
    assert events[0].metadata["change"] == "modified"
    assert events[0].metadata["path"] == str(target)

    # .git edits are ignored.
    (workspace / ".git" / "ignored").write_text("y", encoding="utf-8")
    clock.now += 10.0
    assert sensor.collect() == []

    # Multiple creations are bounded by max_events.
    for idx in range(5):
        (workspace / f"new_{idx}.py").write_text("n", encoding="utf-8")
    clock.now += 10.0
    bounded = sensor.collect()
    assert len(bounded) <= 2
    assert all(e.source == "workspace_watch" for e in bounded)
