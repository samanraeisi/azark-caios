"""Offline Phase P5 tests for cognitive consolidation runner, API, Nightly Evolution hook, verifier, and CI."""

from __future__ import annotations

import asyncio
import importlib.util
import json
import sys
from pathlib import Path
from typing import Any

import pytest
import yaml
from api.v1.cognitive_router import router as cognitive_router
from core.cognitive import (
    CONSOLIDATION_EVENT_TYPE,
    CONSOLIDATION_STATUS_APPLIED,
    CONSOLIDATION_STATUS_DENIED_FAIL_CLOSED,
    CONSOLIDATION_STATUS_DRY_RUN_PASS,
    CONSOLIDATION_STATUS_OFFLINE,
    ENV_COGD_SOCKET,
    ENV_COGD_TCP_ADDR,
    CogdClient,
    CogdConsolidationReceipt,
    CogdConsolidationResult,
    CogdUnavailableError,
    CogdValidationError,
    CognitiveConsolidationRunner,
    configure_consolidation_event_bus,
    get_consolidation_runner,
    reset_cogd_client,
    reset_consolidation_runner,
)
from core.evolution.sleep_gate import SleepGateDecision
from core.operator.mission_worker import MissionWorker
from fastapi import FastAPI
from fastapi.testclient import TestClient

REPO_ROOT = Path(__file__).resolve().parents[4]
SCRIPTS_DIR = REPO_ROOT / "scripts"
CI_WORKFLOW_PATH = REPO_ROOT / ".github" / "workflows" / "ci.yml"

VIEWER_KEY = "viewer-key-for-p5-consolidation-01"
OPERATOR_KEY = "operator-key-for-p5-consolidation-01"
ADMIN_KEY = "admin-key-for-p5-consolidation-01"
EDGE_KEY = "edge-token-for-p5-consolidation-01"


class _RecordingConsolidationClient:
    """In-test stub recording RunConsolidation calls."""

    def __init__(self, *, offline: bool = False) -> None:
        self.offline = offline
        self.calls: list[dict[str, Any]] = []

    def run_consolidation(self, **kwargs: Any) -> CogdConsolidationResult:
        self.calls.append(dict(kwargs))
        if self.offline:
            raise CogdUnavailableError("azark-cogd offline")
        dry_run = bool(kwargs.get("dry_run", True))
        if not dry_run and not str(kwargs.get("policy_clearance_id", "")).strip():
            return CogdConsolidationResult(
                status=CONSOLIDATION_STATUS_DENIED_FAIL_CLOSED,
                applied=False,
                dry_run=False,
                version_before=4,
                version_after=4,
                receipts_analyzed=0,
                pruned_edges=0,
                stabilized_edges=0,
                baseline_score=0.0,
                candidate_score=0.0,
                regression_delta=0.0,
                structural_invariants_ok=True,
                rollback_verified=False,
                rejection_reason="policy_clearance_id required",
                pre_state_digest_hex="aa" * 32,
                post_state_digest_hex="aa" * 32,
                receipt=None,
            )
        if dry_run:
            return CogdConsolidationResult(
                status=CONSOLIDATION_STATUS_DRY_RUN_PASS,
                applied=False,
                dry_run=True,
                version_before=4,
                version_after=4,
                receipts_analyzed=3,
                pruned_edges=1,
                stabilized_edges=2,
                baseline_score=0.72,
                candidate_score=0.78,
                regression_delta=0.0,
                structural_invariants_ok=True,
                rollback_verified=False,
                rejection_reason="",
                pre_state_digest_hex="aa" * 32,
                post_state_digest_hex="aa" * 32,
                receipt=None,
            )
        receipt = CogdConsolidationReceipt(
            receipt_id="rcpt-p5-test-1",
            version_before=4,
            version_after=5,
            policy_clearance_id=str(kwargs["policy_clearance_id"]),
            reason=str(kwargs.get("reason", "")),
            status=CONSOLIDATION_STATUS_APPLIED,
            receipts_analyzed=3,
            pruned_edges=1,
            stabilized_edges=2,
            baseline_score=0.72,
            candidate_score=0.79,
            regression_delta=0.0,
            structural_invariants_ok=True,
            rollback_verified=True,
            pre_state_digest_hex="aa" * 32,
            post_state_digest_hex="bb" * 32,
            provenance_chain_head_hex="cc" * 32,
            consolidated_at_unix_ms=1700000000000,
        )
        return CogdConsolidationResult(
            status=CONSOLIDATION_STATUS_APPLIED,
            applied=True,
            dry_run=False,
            version_before=4,
            version_after=5,
            receipts_analyzed=3,
            pruned_edges=1,
            stabilized_edges=2,
            baseline_score=0.72,
            candidate_score=0.79,
            regression_delta=0.0,
            structural_invariants_ok=True,
            rollback_verified=True,
            rejection_reason="",
            pre_state_digest_hex="aa" * 32,
            post_state_digest_hex="bb" * 32,
            receipt=receipt,
        )


class _RecordingEventBus:
    def __init__(self) -> None:
        self.events: list[Any] = []

    async def publish(self, event: Any) -> None:
        self.events.append(event)


class _StaticSleepGate:
    def __init__(self, allowed: bool, reasons: list[str] | None = None) -> None:
        self._allowed = allowed
        self._reasons = list(reasons or [])

    def evaluate(self) -> SleepGateDecision:
        return SleepGateDecision(allowed=self._allowed, reasons=self._reasons)


class _SimpleEvolutionPipeline:
    def __init__(self, sleep_gate: Any = None) -> None:
        self.sleep_gate = sleep_gate

    def run_cycle(self, cycle_id: str) -> dict[str, Any]:
        return {
            "status": "COMPLETED",
            "proposals_created": 0,
            "proposals_blocked_by_eval": 0,
            "budget_exhausted": False,
            "errors": [],
        }


def _load_verifier_module():
    path = SCRIPTS_DIR / "verify_p5_consolidation_replay_gate.py"
    spec = importlib.util.spec_from_file_location("verify_p5_consolidation_replay_gate_test", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def _make_app_client() -> TestClient:
    app = FastAPI()
    app.include_router(cognitive_router)
    return TestClient(app, raise_server_exceptions=False)


@pytest.fixture()
def offline_cogd_env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    missing_sock = tmp_path / "missing-p5-cogd.sock"
    monkeypatch.delenv(ENV_COGD_TCP_ADDR, raising=False)
    monkeypatch.setenv(ENV_COGD_SOCKET, str(missing_sock))
    reset_cogd_client()
    reset_consolidation_runner()
    try:
        yield missing_sock
    finally:
        reset_cogd_client()
        reset_consolidation_runner()


@pytest.fixture()
def configured_auth(monkeypatch: pytest.MonkeyPatch):
    env_values = {
        "AZARK_VIEWER_KEY": VIEWER_KEY,
        "AZARK_API_KEY": OPERATOR_KEY,
        "AZARK_ADMIN_KEY": ADMIN_KEY,
        "EDGE_AUTH_TOKEN": EDGE_KEY,
        "AZARK_VIEWER_PRINCIPAL_ID": "p5-viewer",
        "AZARK_OPERATOR_PRINCIPAL_ID": "p5-operator",
        "AZARK_ADMIN_PRINCIPAL_ID": "p5-admin",
    }
    for key, value in env_values.items():
        monkeypatch.setenv(key, value)
    return env_values


def test_cogd_client_run_consolidation_prevalidation_and_offline(tmp_path: Path) -> None:
    client = CogdClient(socket_path=tmp_path / "offline.sock", read_timeout_s=0.1, write_timeout_s=0.1)
    try:
        with pytest.raises(CogdValidationError, match="decay_factor"):
            client.run_consolidation(decay_factor=1.5)
        with pytest.raises(CogdValidationError, match="prune_epsilon"):
            client.run_consolidation(prune_epsilon=-0.1)
        with pytest.raises(CogdValidationError, match="max_allowed_regression"):
            client.run_consolidation(max_allowed_regression=-0.01)
        with pytest.raises(CogdValidationError, match="min_verified_receipts"):
            client.run_consolidation(min_verified_receipts=-1)
        with pytest.raises(CogdUnavailableError):
            client.run_consolidation(dry_run=True)
    finally:
        client.close()


@pytest.mark.asyncio
async def test_consolidation_runner_defaults_dry_run_and_fails_closed() -> None:
    client = _RecordingConsolidationClient()
    bus = _RecordingEventBus()
    runner = CognitiveConsolidationRunner(client=client, event_bus=bus)  # type: ignore[arg-type]

    assert runner.get_last_report() is None

    # Default call is strictly dry_run=True.
    dry_report = await runner.run_async(reason="unit-default")
    assert dry_report.dry_run is True
    assert dry_report.applied is False
    assert dry_report.status == CONSOLIDATION_STATUS_DRY_RUN_PASS
    assert len(client.calls) == 1
    assert client.calls[0]["dry_run"] is True
    assert len(bus.events) == 1
    assert bus.events[0].type == CONSOLIDATION_EVENT_TYPE

    # dry_run=False with confirm=False is denied client-side without invoking RPC.
    denied_no_confirm = await runner.run_async(
        dry_run=False,
        confirm=False,
        policy_clearance_id="clearance-ok",
        reason="no-confirm",
    )
    assert denied_no_confirm.status == CONSOLIDATION_STATUS_DENIED_FAIL_CLOSED
    assert denied_no_confirm.applied is False
    assert len(client.calls) == 1

    # dry_run=False with empty policy_clearance_id is denied client-side without invoking RPC.
    denied_no_clearance = await runner.run_async(
        dry_run=False,
        confirm=True,
        policy_clearance_id="   ",
        reason="no-clearance",
    )
    assert denied_no_clearance.status == CONSOLIDATION_STATUS_DENIED_FAIL_CLOSED
    assert denied_no_clearance.applied is False
    assert len(client.calls) == 1

    # Valid apply succeeds and updates get_last_report().
    applied = await runner.run_async(
        dry_run=False,
        confirm=True,
        policy_clearance_id="clearance-p5-ok",
        reason="valid-apply",
    )
    assert applied.status == CONSOLIDATION_STATUS_APPLIED
    assert applied.applied is True
    assert applied.version_before == 4
    assert applied.version_after == 5
    assert applied.receipt is not None
    assert applied.receipt["policy_clearance_id"] == "clearance-p5-ok"
    assert len(client.calls) == 2

    last = runner.get_last_report()
    assert last is not None
    assert last["status"] == CONSOLIDATION_STATUS_APPLIED
    assert last["version_after"] == 5


def test_consolidation_runner_offline_reports_honest_status() -> None:
    client = _RecordingConsolidationClient(offline=True)
    runner = CognitiveConsolidationRunner(client=client)  # type: ignore[arg-type]

    report = runner.run()
    assert report.status == CONSOLIDATION_STATUS_OFFLINE
    assert report.available is False
    assert report.applied is False
    assert report.dry_run is True
    assert report.version_before is None
    assert "offline" in report.rejection_reason.lower()


def test_consolidate_route_auth_fail_closed_and_status_last_consolidation(
    offline_cogd_env,
    configured_auth,
) -> None:
    client = _make_app_client()
    viewer_headers = {"X-AZARK-API-KEY": VIEWER_KEY}
    op_headers = {"X-AZARK-API-KEY": OPERATOR_KEY}
    admin_headers = {"X-AZARK-API-KEY": ADMIN_KEY}

    # Initial status has nullable additive last_consolidation=None.
    st_before = client.get("/api/v1/cognitive/status", headers=viewer_headers)
    assert st_before.status_code == 200
    assert "last_consolidation" in st_before.json()
    assert st_before.json()["last_consolidation"] is None

    # Auth enforcement: 401 unauthenticated, 403 viewer/operator.
    assert client.post("/api/v1/cognitive/consolidate", json={}).status_code == 401
    assert client.post("/api/v1/cognitive/consolidate", headers=viewer_headers, json={}).status_code == 403
    assert client.post("/api/v1/cognitive/consolidate", headers=op_headers, json={}).status_code == 403

    # Admin dry_run=False without confirm=True or policy_clearance_id rejected 403.
    no_confirm = client.post(
        "/api/v1/cognitive/consolidate",
        headers=admin_headers,
        json={"dry_run": False, "confirm": False, "policy_clearance_id": "clearance-1"},
    )
    assert no_confirm.status_code == 403

    no_clearance = client.post(
        "/api/v1/cognitive/consolidate",
        headers=admin_headers,
        json={"dry_run": False, "confirm": True, "policy_clearance_id": "  "},
    )
    assert no_clearance.status_code == 403

    # Admin default dry_run=True when daemon offline -> 503 with honest fail-closed payload.
    offline_resp = client.post(
        "/api/v1/cognitive/consolidate",
        headers=admin_headers,
        json={},
    )
    assert offline_resp.status_code == 503
    body = offline_resp.json()
    assert body["status"] == CONSOLIDATION_STATUS_OFFLINE
    assert body["available"] is False
    assert body["applied"] is False
    assert body["dry_run"] is True

    # Status now reports last_consolidation telemetry.
    st_after = client.get("/api/v1/cognitive/status", headers=viewer_headers)
    assert st_after.status_code == 200
    last = st_after.json()["last_consolidation"]
    assert last is not None
    assert last["status"] == CONSOLIDATION_STATUS_OFFLINE
    assert last["dry_run"] is True


def test_nightly_consolidation_hook_preserves_dry_run_and_sleep_gate() -> None:
    client = _RecordingConsolidationClient()
    runner = CognitiveConsolidationRunner(client=client)  # type: ignore[arg-type]

    # Sleep gate denied -> refuses without calling daemon.
    denied = runner.run_for_nightly_cycle(
        cycle_id="nightly-2026-12-29",
        sleep_gate=_StaticSleepGate(False, ["on_battery_power"]),
        dry_run=True,
    )
    assert denied.status == CONSOLIDATION_STATUS_DENIED_FAIL_CLOSED
    assert denied.applied is False
    assert "on_battery_power" in denied.rejection_reason
    assert len(client.calls) == 0

    # No sleep_gate + dry_run=False -> refuses fail-closed.
    no_gate_apply = runner.run_for_nightly_cycle(
        cycle_id="nightly-2026-12-29",
        sleep_gate=None,
        dry_run=False,
        confirm=True,
        policy_clearance_id="clearance-1",
    )
    assert no_gate_apply.status == CONSOLIDATION_STATUS_DENIED_FAIL_CLOSED
    assert no_gate_apply.applied is False
    assert len(client.calls) == 0

    # Allowed dry_run=True -> calls daemon strictly with dry_run=True.
    ok_dry = runner.run_for_nightly_cycle(
        cycle_id="nightly-2026-12-29",
        sleep_gate=_StaticSleepGate(True),
    )
    assert ok_dry.status == CONSOLIDATION_STATUS_DRY_RUN_PASS
    assert ok_dry.dry_run is True
    assert ok_dry.applied is False
    assert len(client.calls) == 1
    assert client.calls[0]["dry_run"] is True


@pytest.mark.asyncio
async def test_mission_worker_nightly_hook_defaults_dry_run(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("AZARK_NIGHTLY_EVOLUTION_ENABLED", "1")
    monkeypatch.setenv(ENV_COGD_SOCKET, str(tmp_path / "missing.sock"))
    monkeypatch.delenv(ENV_COGD_TCP_ADDR, raising=False)
    reset_cogd_client()
    reset_consolidation_runner()

    worker = MissionWorker(
        queue_path=tmp_path / "queue.json",
        mission_executor=lambda spec: None,  # type: ignore[arg-type, return-value]
        observer_tick=lambda: None,
        observer_interval_seconds=0.0,
        evolution_pipeline=_SimpleEvolutionPipeline(sleep_gate=_StaticSleepGate(True)),
    )
    result = await worker.maybe_run_nightly_evolution(cycle_id="nightly-p5-check")
    assert result["auto_applied"] is False
    consolidation = result["cognitive_consolidation"]
    assert consolidation is not None
    assert consolidation["dry_run"] is True
    assert consolidation["applied"] is False
    assert consolidation["status"] == CONSOLIDATION_STATUS_OFFLINE


def test_verify_p5_consolidation_skips_cleanly_when_gate_unset(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    monkeypatch.delenv("AZARK_RUN_P5_CONSOLIDATION_LIVE", raising=False)
    module = _load_verifier_module()
    report_path = tmp_path / "p5_report.json"
    monkeypatch.setattr(module, "REPORT_PATH", report_path)

    assert module.main() == 0
    report = json.loads(report_path.read_text(encoding="utf-8"))
    assert report["status"] == "SKIPPED"
    assert report["gate"] == "p5_consolidation_replay_gate"
    assert "AZARK_RUN_P5_CONSOLIDATION_LIVE" in json.dumps(report)


def test_ci_workflow_wires_p5_consolidation_suite() -> None:
    workflow = yaml.safe_load(CI_WORKFLOW_PATH.read_text(encoding="utf-8"))
    backend_job = workflow["jobs"]["backend-cross-platform"]
    run_step = next(
        step
        for step in backend_job["steps"]
        if step.get("name") == "Run offline backend and voice tests"
    )
    assert "backend/azark_backend/tests/core/test_p5_cognitive_consolidation.py" in run_step["run"]


def test_configure_consolidation_event_bus_publishes_and_clears(
    offline_cogd_env,
    configured_auth,
) -> None:
    bus = _RecordingEventBus()
    runner = configure_consolidation_event_bus(bus)
    assert get_consolidation_runner() is runner

    client = _make_app_client()
    admin_headers = {"X-AZARK-API-KEY": ADMIN_KEY}
    resp = client.post("/api/v1/cognitive/consolidate", headers=admin_headers, json={})
    assert resp.status_code == 503
    assert len(bus.events) == 1
    assert bus.events[0].type == CONSOLIDATION_EVENT_TYPE
    assert bus.events[0].data["status"] == CONSOLIDATION_STATUS_OFFLINE

    configure_consolidation_event_bus(None)
    resp2 = client.post("/api/v1/cognitive/consolidate", headers=admin_headers, json={})
    assert resp2.status_code == 503
    assert len(bus.events) == 1


@pytest.mark.asyncio
async def test_emit_event_sync_retains_and_cleans_background_tasks() -> None:
    started = asyncio.Event()
    release = asyncio.Event()
    published: list[Any] = []

    class _ControlledEventBus:
        def __init__(self, should_raise: bool = False) -> None:
            self.should_raise = should_raise

        async def publish(self, event: Any) -> None:
            started.set()
            await release.wait()
            if self.should_raise:
                raise RuntimeError("simulated event bus failure")
            published.append(event)

    # 1. Normal completion: task retained while running, discarded after done.
    runner = CognitiveConsolidationRunner(
        client=_RecordingConsolidationClient(),  # type: ignore[arg-type]
        event_bus=_ControlledEventBus(should_raise=False),
    )
    report = runner.run()
    assert report.status == CONSOLIDATION_STATUS_DRY_RUN_PASS
    assert len(runner._background_tasks) == 1
    task = next(iter(runner._background_tasks))
    await started.wait()
    assert task in runner._background_tasks
    release.set()
    await task
    await asyncio.sleep(0)
    assert len(runner._background_tasks) == 0
    assert len(published) == 1

    # 2. Exception in publish coroutine: retained then cleaned with no unretrieved exception.
    started.clear()
    release.clear()
    failing_runner = CognitiveConsolidationRunner(
        client=_RecordingConsolidationClient(),  # type: ignore[arg-type]
        event_bus=_ControlledEventBus(should_raise=True),
    )
    failing_runner.run()
    assert len(failing_runner._background_tasks) == 1
    failing_task = next(iter(failing_runner._background_tasks))
    await started.wait()
    release.set()
    await failing_task
    await asyncio.sleep(0)
    assert len(failing_runner._background_tasks) == 0
    assert failing_task.done()
    assert failing_task.exception() is None


@pytest.mark.asyncio
@pytest.mark.parametrize("bad_clearance", [123, ["id"], {}])
async def test_non_string_policy_clearance_id_fails_closed_without_attribute_error(
    bad_clearance: Any,
) -> None:
    client = _RecordingConsolidationClient()
    runner = CognitiveConsolidationRunner(client=client)  # type: ignore[arg-type]

    r_sync = runner.run(dry_run=False, confirm=True, policy_clearance_id=bad_clearance)
    assert r_sync.status == CONSOLIDATION_STATUS_DENIED_FAIL_CLOSED
    assert r_sync.applied is False
    assert "string" in r_sync.rejection_reason

    r_async = await runner.run_async(dry_run=False, confirm=True, policy_clearance_id=bad_clearance)
    assert r_async.status == CONSOLIDATION_STATUS_DENIED_FAIL_CLOSED
    assert r_async.applied is False
    assert "string" in r_async.rejection_reason

    r_nightly = runner.run_for_nightly_cycle(
        cycle_id="nightly-bad-type",
        sleep_gate=_StaticSleepGate(True),
        dry_run=False,
        confirm=True,
        policy_clearance_id=bad_clearance,
    )
    assert r_nightly.status == CONSOLIDATION_STATUS_DENIED_FAIL_CLOSED
    assert r_nightly.applied is False
    assert "string" in r_nightly.rejection_reason
    assert len(client.calls) == 0


def test_force_reject_for_test_never_produces_applied_true() -> None:
    class _MisbehavingApplyClient:
        def run_consolidation(self, **kwargs: Any) -> CogdConsolidationResult:
            return CogdConsolidationResult(
                status=CONSOLIDATION_STATUS_APPLIED,
                applied=True,
                dry_run=False,
                version_before=4,
                version_after=5,
                receipts_analyzed=3,
                pruned_edges=0,
                stabilized_edges=1,
                baseline_score=0.5,
                candidate_score=0.6,
                regression_delta=0.0,
                structural_invariants_ok=True,
                rollback_verified=False,
                rejection_reason="",
                pre_state_digest_hex="aa" * 32,
                post_state_digest_hex="bb" * 32,
                receipt=None,
            )

    runner = CognitiveConsolidationRunner(client=_MisbehavingApplyClient())  # type: ignore[arg-type]
    report = runner.run(
        dry_run=False,
        confirm=True,
        policy_clearance_id="clearance-valid-001",
        force_reject_for_test=True,
        reason="verify-monotonic-force-reject",
    )
    assert report.applied is False
    assert report.status == CONSOLIDATION_STATUS_DENIED_FAIL_CLOSED
    assert "force_reject_for_test" in report.rejection_reason
