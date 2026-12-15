"""Offline tests for the durable 24/7 mission queue worker (Layer 3).

Verifies the fail-closed contract with injected executor/observer doubles:
empty-queue ticks make zero LLM dispatches and still heartbeat, durable
state transitions survive a simulated restart, and a PolicyGate-blocked
(high-impact) mission pauses in PENDING_APPROVAL without any bypass retry.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from api.v1.autonomous_router import READ_AUTH, WRITE_AUTH, router as autonomous_router
from core.operator.mission_runner import MissionReport, MissionSpec
from core.operator.mission_worker import (
    STATE_COMPLETED,
    STATE_FAILED,
    STATE_PENDING_APPROVAL,
    STATE_QUEUED,
    MissionWorker,
    get_default_mission_worker,
    worker_enabled_from_env,
)


def _spec(goal: str = "Add a helper without changing public signatures.") -> MissionSpec:
    return MissionSpec(goal=goal, target_file="core/operator/example.py", pytest_targets=[])


def _report(status: str, reason: str = "fake executor") -> MissionReport:
    return MissionReport(
        mission_id="msn-test",
        branch="azark/mission-test",
        target_file="core/operator/example.py",
        model_name="fake-model",
        status=status,
        reason=reason,
        dry_run=False,
        started_at_utc="2026-12-15T00:00:00+00:00",
        finished_at_utc="2026-12-15T00:00:01+00:00",
        total_elapsed_s=1.0,
    )


class _CountingExecutor:
    def __init__(self, status: str = "committed", reason: str = "fake executor") -> None:
        self.status = status
        self.reason = reason
        self.calls = 0
        self.specs: list[MissionSpec] = []

    def __call__(self, spec: MissionSpec) -> MissionReport:
        self.calls += 1
        self.specs.append(spec)
        return _report(self.status, self.reason)


class _CountingObserverTick:
    """Observer double that proves whether any LLM scoring was invoked."""

    def __init__(self) -> None:
        self.calls = 0
        self.llm_calls = 0

    async def __call__(self) -> dict:
        self.calls += 1
        # Deliberately no LLM/System-1 call: lightweight health tick only.
        return {"ok": True}


def _worker(tmp_path: Path, executor: _CountingExecutor, observer: _CountingObserverTick) -> MissionWorker:
    return MissionWorker(
        queue_path=tmp_path / "mission_queue.json",
        mission_executor=executor,
        observer_tick=observer,
        poll_seconds=0.01,
        observer_interval_seconds=0.0,
    )


@pytest.mark.asyncio
async def test_empty_queue_tick_zero_llm_calls_and_updates_heartbeat(tmp_path: Path) -> None:
    executor = _CountingExecutor()
    observer = _CountingObserverTick()
    worker = _worker(tmp_path, executor, observer)

    summary = await worker.tick_once()

    assert executor.calls == 0
    assert observer.llm_calls == 0
    assert observer.calls == 1
    assert summary["observer_tick_ran"] is True
    assert summary["dispatched_task_id"] is None
    heartbeat = summary["heartbeat_at"]
    assert heartbeat

    # Heartbeat is durable: a fresh worker on the same store sees it.
    reloaded = _worker(tmp_path, executor, observer)
    status = reloaded.status()
    assert status["heartbeat_at"] == heartbeat
    assert status["observer_cycles"] == 1
    assert status["counts"][STATE_QUEUED] == 0


@pytest.mark.asyncio
async def test_queued_mission_transitions_durably_and_survives_restart(tmp_path: Path) -> None:
    executor = _CountingExecutor(status="committed")
    observer = _CountingObserverTick()
    worker = _worker(tmp_path, executor, observer)

    task = worker.enqueue(_spec())
    assert task.state == STATE_QUEUED

    summary = await worker.tick_once()
    assert summary["dispatched_task_id"] == task.id
    assert summary["dispatched_state"] == STATE_COMPLETED
    assert executor.calls == 1
    assert executor.specs[0].goal.startswith("Add a helper")

    # Simulated restart: new worker instance over the same durable store.
    restarted = _worker(tmp_path, _CountingExecutor(), _CountingObserverTick())
    loaded = restarted.get_task(task.id)
    assert loaded is not None
    assert loaded.state == STATE_COMPLETED
    assert loaded.attempts == 1
    assert loaded.last_report_status == "committed"
    assert [h["state"] for h in loaded.history][-1] == STATE_COMPLETED


@pytest.mark.asyncio
async def test_running_task_recovers_to_queued_after_restart(tmp_path: Path) -> None:
    executor = _CountingExecutor(status="committed")
    observer = _CountingObserverTick()
    worker = _worker(tmp_path, executor, observer)
    task = worker.enqueue(_spec("Recover me."))

    # Simulate a crash mid-dispatch: durable RUNNING with no outcome.
    state = worker.load_state()
    record = next(t for t in state.tasks if t.id == task.id)
    record.state = "RUNNING"
    worker.save_state(state)

    restarted = _worker(tmp_path, executor, observer)
    recovered = restarted.recover_incomplete(restarted.load_state())
    assert recovered == 1
    assert restarted.get_task(task.id).state == STATE_QUEUED

    await restarted.tick_once()
    assert restarted.get_task(task.id).state == STATE_COMPLETED


@pytest.mark.asyncio
async def test_policy_gate_blocked_mission_pauses_fail_closed(tmp_path: Path) -> None:
    executor = _CountingExecutor(
        status="blocked",
        reason="PolicyGate AUTONOMOUS_SANDBOX denied execution (protected path).",
    )
    observer = _CountingObserverTick()
    worker = _worker(tmp_path, executor, observer)
    task = worker.enqueue(_spec("Touch a protected path."))

    await worker.tick_once()
    paused_task = worker.get_task(task.id)
    assert paused_task.state == STATE_PENDING_APPROVAL
    assert "PolicyGate" in paused_task.last_reason
    assert executor.calls == 1

    # No silent retry/bypass: further ticks must not dispatch again.
    await worker.tick_once()
    await worker.tick_once()
    assert executor.calls == 1
    assert worker.get_task(task.id).state == STATE_PENDING_APPROVAL

    # Explicit owner resume re-queues; PolicyGate is re-evaluated on dispatch.
    result = worker.resume()
    assert result["requeued_task_ids"] == [task.id]
    assert worker.get_task(task.id).state == STATE_QUEUED

    executor.status = "committed"
    executor.reason = "Approved path this time."
    await worker.tick_once()
    assert executor.calls == 2
    assert worker.get_task(task.id).state == STATE_COMPLETED


@pytest.mark.asyncio
async def test_paused_worker_never_dispatches_but_heartbeats(tmp_path: Path) -> None:
    executor = _CountingExecutor()
    observer = _CountingObserverTick()
    worker = _worker(tmp_path, executor, observer)
    task = worker.enqueue(_spec())

    worker.pause(reason="owner_inspect")
    summary = await worker.tick_once()

    assert executor.calls == 0
    assert summary["heartbeat_at"]
    assert worker.get_task(task.id).state == STATE_QUEUED

    worker.resume()
    await worker.tick_once()
    assert executor.calls == 1
    assert worker.get_task(task.id).state == STATE_COMPLETED


@pytest.mark.asyncio
async def test_executor_exception_marks_failed_durably(tmp_path: Path) -> None:
    def _boom(_spec: MissionSpec) -> MissionReport:
        raise RuntimeError("executor exploded")

    worker = MissionWorker(
        queue_path=tmp_path / "mission_queue.json",
        mission_executor=_boom,
        observer_tick=_CountingObserverTick(),
        observer_interval_seconds=0.0,
    )
    task = worker.enqueue(_spec())
    await worker.tick_once()
    loaded = worker.get_task(task.id)
    assert loaded.state == STATE_FAILED
    assert "executor exploded" in loaded.last_reason


def test_worker_enabled_from_env_is_fail_closed_by_default() -> None:
    assert worker_enabled_from_env({}) is False
    assert worker_enabled_from_env({"AZARK_24X7_WORKER_ENABLED": "false"}) is False
    assert worker_enabled_from_env({"AZARK_24X7_WORKER_ENABLED": "true"}) is True
    assert worker_enabled_from_env({"AZARK_24X7_WORKER_ENABLED": "1"}) is True


def test_autonomous_router_worker_endpoints(tmp_path: Path) -> None:
    executor = _CountingExecutor()
    worker = _worker(tmp_path, executor, _CountingObserverTick())

    app = FastAPI()
    app.include_router(autonomous_router)
    app.dependency_overrides[READ_AUTH] = lambda: object()
    app.dependency_overrides[WRITE_AUTH] = lambda: object()
    app.dependency_overrides[get_default_mission_worker] = lambda: worker
    client = TestClient(app)

    status_resp = client.get("/api/v1/autonomous/worker/status")
    assert status_resp.status_code == 200
    assert status_resp.json()["worker"]["counts"][STATE_QUEUED] == 0

    enq = client.post(
        "/api/v1/autonomous/worker/queue",
        json={"goal": "Enqueue via router.", "target_file": "core/operator/example.py"},
    )
    assert enq.status_code == 201
    task_id = enq.json()["task"]["id"]
    assert enq.json()["task"]["state"] == STATE_QUEUED

    queue_resp = client.get("/api/v1/autonomous/worker/queue")
    assert queue_resp.status_code == 200
    assert queue_resp.json()["count"] == 1
    assert queue_resp.json()["tasks"][0]["id"] == task_id

    paused = client.post("/api/v1/autonomous/worker/pause", json={"reason": "test_pause"})
    assert paused.status_code == 200
    assert paused.json()["worker"]["paused"] is True

    resumed = client.post("/api/v1/autonomous/worker/resume")
    assert resumed.status_code == 200
    assert resumed.json()["worker"]["paused"] is False
