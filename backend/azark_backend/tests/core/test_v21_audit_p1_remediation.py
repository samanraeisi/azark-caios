"""Offline remediation tests for audit P1 findings 4.1 / 4.2 / 4.3 / 4.4 / 4.7.

Covers worker-launcher store selection, single-statement atomic Postgres
claim, LISTEN lifecycle management in the worker loop, cryptographic
FounderGate-gated distillation promotion/rollback, and mandatory OS sandbox
for write-capable execution profiles. All host interaction is mocked.
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import importlib.util
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional
from uuid import uuid4

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from fastapi import FastAPI
from fastapi.testclient import TestClient

from core.distillation.evaluator import EvaluationSummary, StudentPromotionRegistry
from core.operator.durable_queue import (
    CLAIM_NEXT_TASK_SQL,
    AtomicJsonMissionStore,
    DurableMissionStore,
    PostgresMissionStore,
)
from core.operator.mission_worker import MissionWorker, WorkerQueueState
from core.security.execution_context import TrustedExecutionRegistry
from core.security.founder_gate import (
    FounderApprovalArtifact,
    FounderGate,
    founder_action_fingerprint,
)
from core.security.sandbox import ExecutionSandbox

BACKEND_ROOT = Path(__file__).resolve().parents[2]


# -- 4.1 launcher / worker store selection --------------------------------------


def _load_launcher():
    path = BACKEND_ROOT / "scripts" / "run_24x7_worker.py"
    spec = importlib.util.spec_from_file_location("run_24x7_worker_under_test", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _args(queue: Optional[str]) -> argparse.Namespace:
    return argparse.Namespace(queue=queue, poll_seconds=0.05, observer_seconds=0.0)


def test_launcher_omitted_queue_selects_postgres_from_env(monkeypatch) -> None:
    monkeypatch.setenv("AZARK_DURABLE_STORE", "postgres")
    monkeypatch.setenv("DATABASE_URL", "postgresql://user:pass@localhost:5432/azark")
    launcher = _load_launcher()
    worker = launcher._build_worker(_args(None))
    assert isinstance(worker.store, PostgresMissionStore)
    assert worker.store_backend == "postgres"


def test_launcher_explicit_queue_forces_atomic_json(monkeypatch, tmp_path: Path) -> None:
    monkeypatch.setenv("AZARK_DURABLE_STORE", "postgres")
    monkeypatch.setenv("DATABASE_URL", "postgresql://user:pass@localhost:5432/azark")
    launcher = _load_launcher()
    worker = launcher._build_worker(_args(str(tmp_path / "queue.json")))
    assert isinstance(worker.store, AtomicJsonMissionStore)
    assert worker.store_backend == "atomic_json"


def test_worker_status_exposes_store_backend(tmp_path: Path) -> None:
    worker = MissionWorker(queue_path=tmp_path / "queue.json")
    status = worker.status()
    assert status["store_backend"] == "atomic_json"
    assert status["durable_store"] == "atomic_json"
    assert status["listener_active"] is False


# -- 4.3 single atomic CTE claim ---------------------------------------------------


class _RecordingConn:
    def __init__(self, row=None):
        self.statements: List[tuple[str, tuple]] = []
        self.row = row

    async def fetchrow(self, sql, *params):
        self.statements.append((sql, params))
        return self.row

    async def execute(self, sql, *params):
        self.statements.append((sql, params))
        return "OK"


@pytest.mark.asyncio
async def test_postgres_claim_is_single_atomic_cte_statement() -> None:
    assert "WITH next_task AS" in CLAIM_NEXT_TASK_SQL
    assert "FOR UPDATE SKIP LOCKED" in CLAIM_NEXT_TASK_SQL
    assert "RETURNING" in CLAIM_NEXT_TASK_SQL

    conn = _RecordingConn(row={"task_id": "wq-1", "record_payload": "{}"})
    store = PostgresMissionStore(dsn="postgresql://x/y", connection=conn)
    claimed = await store.claim_next_task()
    assert claimed == "wq-1"
    assert len(conn.statements) == 1
    sql, params = conn.statements[0]
    assert "WITH next_task AS" in sql
    assert "FOR UPDATE SKIP LOCKED" in sql
    assert "UPDATE azark_missions" in sql
    assert "RETURNING" in sql
    assert params == ("RUNNING",)


@pytest.mark.asyncio
async def test_postgres_claim_empty_queue_returns_none_single_statement() -> None:
    conn = _RecordingConn(row=None)
    store = PostgresMissionStore(dsn="postgresql://x/y", connection=conn)
    assert await store.claim_next_task() is None
    assert len(conn.statements) == 1


# -- 4.2 LISTEN lifecycle -----------------------------------------------------------


class _FakeListenerConn:
    def __init__(self):
        self.statements: List[str] = []
        self.listeners: List[tuple[str, Any]] = []

    async def execute(self, sql, *params):
        self.statements.append(str(sql))
        return "OK"

    def add_listener(self, channel, callback):
        self.listeners.append((channel, callback))


class _FakeAcquire:
    def __init__(self, conn, tracker):
        self.conn = conn
        self.tracker = tracker

    async def __aenter__(self):
        return self.conn

    async def __aexit__(self, *exc):
        self.tracker["exited"] = True
        return False


class _FakePool:
    def __init__(self, conn):
        self.conn = conn
        self.tracker: Dict[str, Any] = {}

    def acquire(self):
        return _FakeAcquire(self.conn, self.tracker)


@pytest.mark.asyncio
async def test_postgres_listener_start_stop_lifecycle() -> None:
    conn = _FakeListenerConn()
    pool = _FakePool(conn)
    store = PostgresMissionStore(dsn="postgresql://x/y", pool=pool)

    assert store.listener_active is False
    assert await store.start_listening() is True
    assert store.listener_active is True
    assert any(sql.startswith("LISTEN azark_mission_events") for sql in conn.statements)
    assert conn.listeners and conn.listeners[0][0] == "azark_mission_events"

    callback = conn.listeners[0][1]
    callback(conn, 1, "azark_mission_events", "{}")
    assert store._wakeup_event is not None and store._wakeup_event.is_set()

    await store.stop_listening()
    assert store.listener_active is False
    assert pool.tracker.get("exited") is True
    assert any(sql.startswith("UNLISTEN") for sql in conn.statements)


class _BrokenPool:
    def acquire(self):
        async def _enter():
            raise ConnectionError("pool unavailable")

        class _Ctx:
            def __await__(self):
                return _enter().__await__()

            async def __aenter__(self):
                raise ConnectionError("pool unavailable")

            async def __aexit__(self, *exc):
                return False

        return _Ctx()


@pytest.mark.asyncio
async def test_postgres_listener_failure_never_claims_active() -> None:
    store = PostgresMissionStore(dsn="postgresql://x/y", pool=_BrokenPool())
    assert await store.start_listening() is False
    assert store.listener_active is False


class _FakeWorkerStore(DurableMissionStore):
    kind = "fake"

    def __init__(self, *, fail_first_start: bool = False):
        self.path = None
        self.safety_poll_seconds = 0.05
        self.start_calls = 0
        self.stop_calls = 0
        self._fail_first = fail_first_start
        self._active = False

    def load_state(self, state_model=None):
        return WorkerQueueState()

    def save_state(self, state):
        return None

    async def load_state_async(self, state_model=None):
        return WorkerQueueState()

    async def save_state_async(self, state):
        return None

    @property
    def listener_active(self) -> bool:
        return self._active

    async def start_listening(self, handler=None) -> bool:
        self.start_calls += 1
        if self._fail_first and self.start_calls == 1:
            return False
        self._active = True
        return True

    async def stop_listening(self) -> None:
        self.stop_calls += 1
        self._active = False


async def _observer() -> Dict[str, Any]:
    return {"ok": True}


@pytest.mark.asyncio
async def test_worker_run_forever_starts_and_stops_listener() -> None:
    store = _FakeWorkerStore()
    worker = MissionWorker(
        durable_store=store,
        observer_tick=_observer,
        observer_interval_seconds=3600.0,
        poll_seconds=0.05,
    )
    ticks = await worker.run_forever(max_ticks=2)
    assert ticks == 2
    assert store.start_calls >= 1
    assert store.stop_calls == 1
    assert worker.listener_active is False
    assert worker.status()["listener_active"] is False


@pytest.mark.asyncio
async def test_worker_run_forever_reconnects_listener_after_failure(monkeypatch) -> None:
    from types import SimpleNamespace
    import core.operator.mission_worker as mission_worker_module

    clock = [100.0]
    monkeypatch.setattr(
        mission_worker_module, "time", SimpleNamespace(monotonic=lambda: clock[0])
    )

    store = _FakeWorkerStore(fail_first_start=True)
    worker = MissionWorker(
        durable_store=store,
        observer_tick=_observer,
        observer_interval_seconds=3600.0,
        poll_seconds=0.05,
    )
    orig_wait = worker._wait_for_next_wakeup

    async def _wait_and_advance_backoff(stop_event):
        await orig_wait(stop_event)
        clock[0] += mission_worker_module.LISTENER_RETRY_BASE_SECONDS + 0.1

    monkeypatch.setattr(worker, "_wait_for_next_wakeup", _wait_and_advance_backoff)
    ticks = await worker.run_forever(max_ticks=2)
    assert ticks == 2
    assert store.start_calls >= 2  # initial failure, then reconnect succeeded
    assert store.stop_calls == 1


# -- 4.7 sandbox execution profiles --------------------------------------------------


def test_builder_profile_requires_bwrap_on_linux(tmp_path: Path) -> None:
    sandbox = ExecutionSandbox(
        tmp_path, bwrap_path="", platform="linux", execution_profile="builder"
    )
    assert sandbox.require_os_sandbox is True
    assert sandbox.is_write_capable is True
    with pytest.raises(RuntimeError, match="bubblewrap"):
        sandbox.build_command(["python", "-m", "pytest"])


def test_untrusted_write_profile_requires_bwrap_on_linux(tmp_path: Path) -> None:
    sandbox = ExecutionSandbox(
        tmp_path, bwrap_path="", platform="linux", execution_profile="untrusted_write"
    )
    with pytest.raises(RuntimeError, match="bubblewrap"):
        sandbox.build_command(["python", "-c", "pass"])


def test_readonly_diagnostic_profile_stays_opt_in(tmp_path: Path) -> None:
    sandbox = ExecutionSandbox(
        tmp_path, bwrap_path="", platform="linux", execution_profile="readonly_diagnostic"
    )
    assert sandbox.require_os_sandbox is False
    assert sandbox.build_command(["python", "-m", "pytest"]) == ["python", "-m", "pytest"]


def test_per_call_builder_profile_and_windows_fallback(tmp_path: Path) -> None:
    sandbox = ExecutionSandbox(tmp_path, bwrap_path="", platform="linux")
    with pytest.raises(RuntimeError, match="bubblewrap"):
        sandbox.build_command(["python", "-m", "pytest"], execution_profile="builder")

    windows = ExecutionSandbox(
        tmp_path, platform="win32", execution_profile="builder"
    )
    assert windows.build_command(["python", "-m", "pytest"]) == ["python", "-m", "pytest"]
    assert windows.last_command_metadata["execution_profile"] == "builder"

    with pytest.raises(ValueError):
        ExecutionSandbox(tmp_path, execution_profile="bogus-profile")


def test_builder_profile_with_bwrap_builds_isolated_command(tmp_path: Path) -> None:
    sandbox = ExecutionSandbox(
        tmp_path, bwrap_path="/usr/bin/bwrap", platform="linux", execution_profile="builder"
    )
    command = sandbox.build_command(["python", "-m", "pytest"])
    assert command[0] == "/usr/bin/bwrap"
    assert "--unshare-net" in command
    metadata = sandbox.last_command_metadata
    assert metadata["execution_profile"] == "builder"
    assert metadata["require_os_sandbox"] is True


# -- 4.4 distillation FounderGate promotion/rollback ---------------------------------


def _make_founder_gate():
    private_key = Ed25519PrivateKey.generate()
    registry = TrustedExecutionRegistry(":memory:")
    gate = FounderGate(registry, private_key.public_key(), "founder-test")
    return gate, private_key


def _signed_artifact(
    private_key,
    *,
    action: str,
    target_scope: str,
    arguments: Dict[str, Any],
    manifest_hash_value: str,
    issued_offset_seconds: int = 0,
    expires_offset_seconds: int = 300,
):
    now = datetime.now(timezone.utc)
    unsigned = FounderApprovalArtifact(
        grant_id=uuid4(),
        founder_id="founder-test",
        action=action,
        target_scope=target_scope,
        action_fingerprint=founder_action_fingerprint(action, target_scope, arguments),
        manifest_hash=manifest_hash_value,
        issued_at=now + timedelta(seconds=issued_offset_seconds),
        expires_at=now + timedelta(seconds=expires_offset_seconds),
        signature="placeholder",
    )
    return unsigned.model_copy(
        update={"signature": base64.b64encode(private_key.sign(unsigned.signing_payload())).decode("ascii")}
    )


def _registry_with_passing_eval(tmp_path: Path) -> StudentPromotionRegistry:
    registry = StudentPromotionRegistry(tmp_path / "student_registry.json")
    registry.record_evaluation(
        EvaluationSummary(
            eval_id="eval-1",
            created_at=datetime.now(timezone.utc).isoformat(),
            candidate_model="azark-engineer:v3",
            baseline_model="baseline",
            candidate_score=0.9,
            baseline_score=0.8,
            delta=0.1,
            passed_gate=True,
            requires_owner_approval=True,
            suite_scores={"security_guard": {"candidate": 1.0, "baseline": 1.0}},
            details=[],
            employee_role="engineer",
        )
    )
    return registry


def _distillation_client(monkeypatch, registry, gate):
    import api.v1.distillation_lifecycle_router as router_module

    app = FastAPI()
    app.include_router(router_module.router)
    app.dependency_overrides[router_module.ADMIN_AUTH] = lambda: object()
    monkeypatch.setattr(router_module, "_get_registry", lambda: registry)
    monkeypatch.setattr(router_module, "_get_founder_gate", lambda request: gate)
    return TestClient(app, raise_server_exceptions=False)


def _promote_artifact(private_key, bindings):
    return _signed_artifact(
        private_key,
        action=bindings["action"],
        target_scope=bindings["target_scope"],
        arguments=bindings["arguments"],
        manifest_hash_value=bindings["manifest_hash"],
    )


def test_promote_boolean_only_denied_at_http_route(tmp_path: Path, monkeypatch) -> None:
    registry = _registry_with_passing_eval(tmp_path)
    gate, _priv = _make_founder_gate()
    client = _distillation_client(monkeypatch, registry, gate)

    resp = client.post(
        "/api/v1/distillation/promote",
        json={"eval_id": "eval-1", "owner_approved": True},
    )
    assert resp.status_code == 403
    assert registry.get_state()["active_student"] == registry.get_state()["baseline_model"]


def test_promote_with_valid_founder_grant_and_replay_rejected(
    tmp_path: Path, monkeypatch
) -> None:
    registry = _registry_with_passing_eval(tmp_path)
    gate, priv = _make_founder_gate()
    client = _distillation_client(monkeypatch, registry, gate)
    bindings = registry.promotion_bindings("eval-1")
    artifact = _promote_artifact(priv, bindings)
    body = {
        "eval_id": "eval-1",
        "candidate_model_digest": bindings["candidate_model_digest"],
        "founder_artifact": artifact.model_dump(mode="json"),
    }

    ok = client.post("/api/v1/distillation/promote", json=body)
    assert ok.status_code == 200, ok.text
    assert ok.json()["active_student"] == "azark-engineer:v3"
    assert ok.json()["founder_verified"] is True

    replay = client.post("/api/v1/distillation/promote", json=body)
    assert replay.status_code == 403


def test_promote_tampered_digest_expired_and_wrong_action_rejected(
    tmp_path: Path, monkeypatch
) -> None:
    # Tampered client digest (checked before grant consumption).
    registry = _registry_with_passing_eval(tmp_path)
    gate, priv = _make_founder_gate()
    client = _distillation_client(monkeypatch, registry, gate)
    bindings = registry.promotion_bindings("eval-1")
    artifact = _promote_artifact(priv, bindings)
    tampered = client.post(
        "/api/v1/distillation/promote",
        json={
            "eval_id": "eval-1",
            "candidate_model_digest": "0" * 64,
            "founder_artifact": artifact.model_dump(mode="json"),
        },
    )
    assert tampered.status_code == 403

    # Tampered manifest hash inside a correctly-signed artifact.
    registry2 = _registry_with_passing_eval(tmp_path / "second")
    gate2, priv2 = _make_founder_gate()
    client2 = _distillation_client(monkeypatch, registry2, gate2)
    bindings2 = registry2.promotion_bindings("eval-1")
    bad_manifest = _signed_artifact(
        priv2,
        action=bindings2["action"],
        target_scope=bindings2["target_scope"],
        arguments=bindings2["arguments"],
        manifest_hash_value=hashlib.sha256(b"tampered").hexdigest(),
    )
    resp = client2.post(
        "/api/v1/distillation/promote",
        json={"eval_id": "eval-1", "founder_artifact": bad_manifest.model_dump(mode="json")},
    )
    assert resp.status_code == 403

    # Expired grant.
    registry3 = _registry_with_passing_eval(tmp_path / "third")
    gate3, priv3 = _make_founder_gate()
    client3 = _distillation_client(monkeypatch, registry3, gate3)
    bindings3 = registry3.promotion_bindings("eval-1")
    expired = _signed_artifact(
        priv3,
        action=bindings3["action"],
        target_scope=bindings3["target_scope"],
        arguments=bindings3["arguments"],
        manifest_hash_value=bindings3["manifest_hash"],
        issued_offset_seconds=-600,
        expires_offset_seconds=-60,
    )
    resp = client3.post(
        "/api/v1/distillation/promote",
        json={"eval_id": "eval-1", "founder_artifact": expired.model_dump(mode="json")},
    )
    assert resp.status_code == 403

    # Wrong action (rollback grant presented for promote).
    registry4 = _registry_with_passing_eval(tmp_path / "fourth")
    gate4, priv4 = _make_founder_gate()
    client4 = _distillation_client(monkeypatch, registry4, gate4)
    bindings4 = registry4.promotion_bindings("eval-1")
    wrong_action = _signed_artifact(
        priv4,
        action="distillation.rollback",
        target_scope=bindings4["target_scope"],
        arguments=bindings4["arguments"],
        manifest_hash_value=bindings4["manifest_hash"],
    )
    resp = client4.post(
        "/api/v1/distillation/promote",
        json={"eval_id": "eval-1", "founder_artifact": wrong_action.model_dump(mode="json")},
    )
    assert resp.status_code == 403


def test_rollback_requires_and_accepts_founder_grant(tmp_path: Path, monkeypatch) -> None:
    registry = _registry_with_passing_eval(tmp_path)
    # Initial promotion uses a signed single-use FounderGate grant to set up
    # previous_student for rollback binding.
    promote_gate, promote_priv = _make_founder_gate()
    promote_bindings = registry.promotion_bindings("eval-1")
    promote_artifact = _promote_artifact(promote_priv, promote_bindings)
    promoted = registry.promote(
        "eval-1",
        owner_approved=False,
        founder_gate=promote_gate,
        founder_artifact=promote_artifact,
        candidate_model_digest=promote_bindings["candidate_model_digest"],
    )
    assert promoted["active_student"] == "azark-engineer:v3"

    gate, priv = _make_founder_gate()
    client = _distillation_client(monkeypatch, registry, gate)

    denied = client.post("/api/v1/distillation/rollback", json={"owner_approved": True})
    assert denied.status_code == 403
    assert registry.get_state()["active_student"] == "azark-engineer:v3"

    bindings = registry.rollback_bindings()
    artifact = _signed_artifact(
        priv,
        action=bindings["action"],
        target_scope=bindings["target_scope"],
        arguments=bindings["arguments"],
        manifest_hash_value=bindings["manifest_hash"],
    )
    ok = client.post(
        "/api/v1/distillation/rollback",
        json={
            "candidate_model_digest": bindings["candidate_model_digest"],
            "founder_artifact": artifact.model_dump(mode="json"),
        },
    )
    assert ok.status_code == 200, ok.text
    assert ok.json()["active_student"] != "azark-engineer:v3"
    assert ok.json()["active_student"] == registry.get_state()["baseline_model"]
    assert ok.json()["founder_verified"] is True
