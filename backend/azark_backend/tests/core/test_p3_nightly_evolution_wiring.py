"""Offline integration tests for Phase 3 nightly evolution live wiring.

Covers:
- ``api.v1.evolution_router`` endpoints, RBAC fail-closed auth, idempotent
  cycle execution, SHA-256 tamper protection, approval/rejection lifecycle,
  status/listing, and runtime accessor seams backed by ``FileProposalStore``.
- ``core.operator.mission_worker.MissionWorker`` opt-in nightly evolution hook:
  env gating (off by default), idempotency, strict non-autonomy
  (``PENDING_OWNER_APPROVAL`` only), idle-only execution, and non-crash
  exception handling.

100% offline: no Postgres, Qdrant, Neo4j, Docker, Ollama, or network calls.
"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from api.v1.evolution_router import (
    ENV_EVOLUTION_STATE_DIR,
    default_evolution_state_dir,
    get_nightly_evolution_pipeline,
    reset_nightly_evolution_pipeline,
    router as evolution_router,
    set_nightly_evolution_pipeline,
)
from core.evolution.models import EpisodicTrace
from core.evolution.pipeline import FileProposalStore, NightlyEvolutionPipeline
from core.operator.mission_runner import MissionReport, MissionSpec
from core.operator.mission_worker import (
    MissionWorker,
    nightly_evolution_enabled_from_env,
)


def _fresh_token(prefix: str) -> str:
    return f"{prefix}-{uuid4().hex}"


@pytest.fixture()
def auth_tokens(monkeypatch: pytest.MonkeyPatch) -> dict[str, str]:
    tokens = {
        "viewer": _fresh_token("viewer-role"),
        "operator": _fresh_token("operator-role"),
        "admin": _fresh_token("admin-role"),
        "edge": _fresh_token("edge-stream"),
    }
    monkeypatch.setenv("AZARK_VIEWER_KEY", tokens["viewer"])
    monkeypatch.setenv("AZARK_API_KEY", tokens["operator"])
    monkeypatch.setenv("AZARK_ADMIN_KEY", tokens["admin"])
    monkeypatch.setenv("EDGE_AUTH_TOKEN", tokens["edge"])
    monkeypatch.setenv("AZARK_ADMIN_PRINCIPAL_ID", "owner-principal")
    monkeypatch.setenv("AZARK_OPERATOR_PRINCIPAL_ID", "operator-principal")
    monkeypatch.setenv("AZARK_VIEWER_PRINCIPAL_ID", "viewer-principal")
    return tokens


@pytest.fixture()
def evolution_client(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, auth_tokens: dict[str, str]
) -> tuple[TestClient, Path, dict[str, str]]:
    state_dir = tmp_path / "evolution_state"
    monkeypatch.setenv(ENV_EVOLUTION_STATE_DIR, str(state_dir))
    reset_nightly_evolution_pipeline()
    app = FastAPI()
    app.include_router(evolution_router)
    client = TestClient(app)
    try:
        yield client, state_dir, auth_tokens
    finally:
        reset_nightly_evolution_pipeline()


def _headers(token: str) -> dict[str, str]:
    return {"X-AZARK-API-KEY": token}


def _sample_trace(
    trace_id: str,
    *,
    domain: str = "routing",
    intent: str = "select model",
    lesson: str = "Prefer deterministic checks before escalation.",
    sensitivity: str = "INTERNAL",
) -> dict[str, Any]:
    return {
        "trace_id": trace_id,
        "domain": domain,
        "intent": intent,
        "outcome": "success",
        "tool_calls": [{"name": "verify_output"}],
        "latency_ms": 15.0,
        "tokens_used": 90,
        "lessons": [lesson],
        "sensitivity": sensitivity,
    }


def _sample_spec() -> MissionSpec:
    return MissionSpec(
        goal="Verify idle evolution hook wiring.",
        target_file="core/operator/example.py",
        pytest_targets=[],
    )


class _RecordingObserver:
    def __init__(self) -> None:
        self.calls = 0

    async def __call__(self) -> dict[str, bool]:
        self.calls += 1
        return {"ok": True}


class _RecordingExecutor:
    def __init__(self, status: str = "committed") -> None:
        self.status = status
        self.calls = 0

    def __call__(self, _spec: MissionSpec) -> MissionReport:
        self.calls += 1
        return MissionReport(
            mission_id="msn-evo-test",
            branch="azark/mission-evo-test",
            target_file="core/operator/example.py",
            model_name="offline-runner",
            status=self.status,
            reason="offline verification",
            dry_run=False,
            started_at_utc="2026-12-20T00:00:00+00:00",
            finished_at_utc="2026-12-20T00:00:01+00:00",
            total_elapsed_s=1.0,
        )


class _CountingPipeline:
    def __init__(self, proposals_created: int = 1, should_raise: bool = False) -> None:
        self.calls: list[str] = []
        self._seen: set[str] = set()
        self.proposals_created = proposals_created
        self.should_raise = should_raise

    def run_cycle(self, cycle_id: str) -> dict[str, Any]:
        self.calls.append(cycle_id)
        if self.should_raise:
            raise RuntimeError("evolution pipeline failure")
        if cycle_id in self._seen:
            return {
                "cycle_id": cycle_id,
                "status": "COMPLETED",
                "proposals_created": 0,
                "proposals_blocked_by_eval": 0,
                "budget_exhausted": False,
                "errors": ["idempotent_rerun: cycle already processed"],
            }
        self._seen.add(cycle_id)
        return {
            "cycle_id": cycle_id,
            "status": "COMPLETED",
            "proposals_created": self.proposals_created,
            "proposals_blocked_by_eval": 0,
            "budget_exhausted": False,
            "errors": [],
        }


# ------------------------------------------------------------ router seams


def test_runtime_accessor_seams_and_state_dir(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    state_dir = tmp_path / "custom_evo"
    monkeypatch.setenv(ENV_EVOLUTION_STATE_DIR, str(state_dir))
    reset_nightly_evolution_pipeline()
    try:
        assert default_evolution_state_dir() == state_dir
        pipeline = get_nightly_evolution_pipeline()
        assert isinstance(pipeline.proposal_store, FileProposalStore)
        assert pipeline.proposal_store.path == state_dir / "evolution_proposals.json"

        custom = NightlyEvolutionPipeline(
            proposal_store=FileProposalStore(tmp_path / "override.json")
        )
        set_nightly_evolution_pipeline(custom)
        assert get_nightly_evolution_pipeline() is custom

        reset_nightly_evolution_pipeline()
        rebuilt = get_nightly_evolution_pipeline()
        assert rebuilt is not custom
        assert rebuilt.proposal_store.path == state_dir / "evolution_proposals.json"
    finally:
        reset_nightly_evolution_pipeline()


# ------------------------------------------------------------ auth boundary


def test_evolution_endpoints_fail_closed_auth(
    evolution_client: tuple[TestClient, Path, dict[str, str]],
) -> None:
    client, _state_dir, tokens = evolution_client

    # Missing credentials -> 401 on all endpoints.
    assert client.get("/api/v1/evolution/status").status_code == 401
    assert client.get("/api/v1/evolution/proposals").status_code == 401
    assert (
        client.post("/api/v1/evolution/cycles/run", json={"cycle_id": "c-auth"}).status_code
        == 401
    )
    assert (
        client.post(
            "/api/v1/evolution/proposals/prop-1/approve",
            json={"expected_sha256": "a" * 64, "reason": "check"},
        ).status_code
        == 401
    )
    assert (
        client.post(
            "/api/v1/evolution/proposals/prop-1/reject",
            json={"reason": "check"},
        ).status_code
        == 401
    )

    # Edge telemetry token is rejected on HTTP endpoints -> 401.
    assert (
        client.get("/api/v1/evolution/status", headers=_headers(tokens["edge"])).status_code
        == 401
    )

    # READ role can read status/proposals but cannot run cycles or review proposals.
    viewer = _headers(tokens["viewer"])
    assert client.get("/api/v1/evolution/status", headers=viewer).status_code == 200
    assert client.get("/api/v1/evolution/proposals", headers=viewer).status_code == 200
    assert (
        client.post(
            "/api/v1/evolution/cycles/run",
            headers=viewer,
            json={"cycle_id": "c-viewer"},
        ).status_code
        == 403
    )
    assert (
        client.post(
            "/api/v1/evolution/proposals/prop-1/approve",
            headers=viewer,
            json={"expected_sha256": "a" * 64, "reason": "denied"},
        ).status_code
        == 403
    )
    assert (
        client.post(
            "/api/v1/evolution/proposals/prop-1/reject",
            headers=viewer,
            json={"reason": "denied"},
        ).status_code
        == 403
    )

    # OPERATOR role cannot run cycles or approve/reject (ADMIN/owner required).
    operator = _headers(tokens["operator"])
    assert (
        client.post(
            "/api/v1/evolution/cycles/run",
            headers=operator,
            json={"cycle_id": "c-operator"},
        ).status_code
        == 403
    )
    assert (
        client.post(
            "/api/v1/evolution/proposals/prop-1/approve",
            headers=operator,
            json={"expected_sha256": "a" * 64, "reason": "denied"},
        ).status_code
        == 403
    )
    assert (
        client.post(
            "/api/v1/evolution/proposals/prop-1/reject",
            headers=operator,
            json={"reason": "denied"},
        ).status_code
        == 403
    )


# ------------------------------------------- cycle execution & non-autonomy


def test_cycle_run_persists_pending_proposals_and_is_idempotent(
    evolution_client: tuple[TestClient, Path, dict[str, str]],
) -> None:
    client, state_dir, tokens = evolution_client
    admin = _headers(tokens["admin"])
    viewer = _headers(tokens["viewer"])

    traces = [
        _sample_trace("t-clean-1", domain="routing", intent="select model"),
        _sample_trace(
            "t-secret-1",
            domain="secrets",
            intent="restricted",
            lesson="classified-marker-do-not-emit",
            sensitivity="SECRET",
        ),
    ]
    run_resp = client.post(
        "/api/v1/evolution/cycles/run",
        headers=admin,
        json={"cycle_id": "cycle-2026-12-20", "traces": traces},
    )
    assert run_resp.status_code == 200
    body = run_resp.json()
    assert body["cycle_id"] == "cycle-2026-12-20"
    assert body["non_autonomous"] is True
    assert body["auto_applied"] is False
    assert body["report"]["status"] == "COMPLETED"
    assert body["report"]["traces_scanned"] == 2
    assert body["report"]["traces_skipped_sensitive"] == 1
    assert body["report"]["proposals_created"] == 1
    assert len(body["proposals"]) == 1

    proposal = body["proposals"][0]
    assert proposal["status"] == "PENDING_OWNER_APPROVAL"
    assert len(proposal["content_sha256"]) == 64
    assert "t-secret-1" not in proposal["evidence_trace_ids"]
    assert "classified-marker-do-not-emit" not in json.dumps(proposal)

    # Atomic store exists under configured AZARK_EVOLUTION_STATE_DIR.
    assert (state_dir / "evolution_proposals.json").is_file()

    # Re-running the same cycle_id is idempotent (no duplicate proposal created).
    replay_resp = client.post(
        "/api/v1/evolution/cycles/run",
        headers=admin,
        json={"cycle_id": "cycle-2026-12-20", "traces": traces},
    )
    assert replay_resp.status_code == 200
    replay_body = replay_resp.json()
    assert replay_body["report"]["proposals_created"] == 0
    assert any("idempotent_rerun" in e for e in replay_body["report"]["errors"])

    # Status and proposal listing reflect persisted state accurately.
    status_resp = client.get("/api/v1/evolution/status", headers=viewer)
    assert status_resp.status_code == 200
    status_body = status_resp.json()
    assert status_body["ready"] is True
    assert status_body["non_autonomous"] is True
    assert status_body["auto_apply_enabled"] is False
    assert status_body["counts"]["pending_owner_approval"] == 1
    assert status_body["counts"]["approved"] == 0
    assert status_body["counts"]["rejected"] == 0
    assert status_body["counts"]["total"] == 1
    assert status_body["last_cycle_report"]["cycle_id"] == "cycle-2026-12-20"

    # Simulated restart: reset seam and verify last_cycle_report reloads from store.
    reset_nightly_evolution_pipeline()
    reloaded_status = client.get("/api/v1/evolution/status", headers=viewer)
    assert reloaded_status.status_code == 200
    assert reloaded_status.json()["last_cycle_report"]["cycle_id"] == "cycle-2026-12-20"

    # Filtering works and invalid status filter fails with 400.
    filtered = client.get(
        "/api/v1/evolution/proposals?status=PENDING_OWNER_APPROVAL", headers=viewer
    )
    assert filtered.status_code == 200
    assert filtered.json()["count"] == 1
    assert (
        client.get("/api/v1/evolution/proposals?status=APPROVED", headers=viewer).json()[
            "count"
        ]
        == 0
    )
    assert (
        client.get("/api/v1/evolution/proposals?status=BOGUS", headers=viewer).status_code
        == 400
    )


def test_cycle_run_budget_cap_cannot_exceed_pipeline_limit(
    evolution_client: tuple[TestClient, Path, dict[str, str]],
) -> None:
    client, state_dir, tokens = evolution_client
    set_nightly_evolution_pipeline(
        NightlyEvolutionPipeline(
            proposal_store=FileProposalStore(state_dir / "evolution_proposals.json"),
            max_proposals_per_cycle=1,
            max_traces_per_cycle=10,
            max_runtime_seconds=30.0,
        )
    )
    traces = [
        _sample_trace("t-1", domain="domain-a", intent="intent-a", lesson="Lesson A"),
        _sample_trace("t-2", domain="domain-b", intent="intent-b", lesson="Lesson B"),
    ]
    resp = client.post(
        "/api/v1/evolution/cycles/run",
        headers=_headers(tokens["admin"]),
        json={
            "cycle_id": "cycle-budget",
            "traces": traces,
            "max_proposals_per_cycle": 50,
        },
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["report"]["proposals_created"] == 1
    assert body["report"]["budget_exhausted"] is True
    assert body["report"]["status"] == "BUDGET_EXHAUSTED"


# ------------------------------------ approve / reject / tamper fail-closed


def test_approve_mismatch_and_tamper_fail_closed_with_409(
    evolution_client: tuple[TestClient, Path, dict[str, str]],
) -> None:
    client, state_dir, tokens = evolution_client
    admin = _headers(tokens["admin"])

    run_resp = client.post(
        "/api/v1/evolution/cycles/run",
        headers=admin,
        json={
            "cycle_id": "cycle-tamper",
            "traces": [_sample_trace("t-tamper")],
        },
    )
    assert run_resp.status_code == 200
    proposal = run_resp.json()["proposals"][0]
    proposal_id = proposal["proposal_id"]
    original_sha = proposal["content_sha256"]

    # Wrong expected_sha256 -> 409 Conflict, still pending.
    mismatch = client.post(
        f"/api/v1/evolution/proposals/{proposal_id}/approve",
        headers=admin,
        json={"expected_sha256": "0" * 64, "reason": "mismatched hash"},
    )
    assert mismatch.status_code == 409
    assert (
        client.get("/api/v1/evolution/proposals", headers=admin).json()["proposals"][0][
            "status"
        ]
        == "PENDING_OWNER_APPROVAL"
    )

    # Blank expected_sha256 / reason rejected (422).
    assert (
        client.post(
            f"/api/v1/evolution/proposals/{proposal_id}/approve",
            headers=admin,
            json={"expected_sha256": "   ", "reason": "blank hash"},
        ).status_code
        == 422
    )
    assert (
        client.post(
            f"/api/v1/evolution/proposals/{proposal_id}/approve",
            headers=admin,
            json={"expected_sha256": original_sha, "reason": "   "},
        ).status_code
        == 422
    )

    # Mutate stored JSON on disk after creation -> tamper detected even with original hash.
    store_file = state_dir / "evolution_proposals.json"
    data = json.loads(store_file.read_text(encoding="utf-8"))
    data["proposals"][proposal_id]["summary"] = "Tampered summary content"
    store_file.write_text(json.dumps(data, indent=2), encoding="utf-8")

    tampered_resp = client.post(
        f"/api/v1/evolution/proposals/{proposal_id}/approve",
        headers=admin,
        json={"expected_sha256": original_sha, "reason": "should fail closed"},
    )
    assert tampered_resp.status_code == 409
    assert "tamper" in tampered_resp.json()["detail"].lower() or (
        "mismatch" in tampered_resp.json()["detail"].lower()
    )


def test_approve_and_reject_lifecycle_and_error_codes(
    evolution_client: tuple[TestClient, Path, dict[str, str]],
) -> None:
    client, _state_dir, tokens = evolution_client
    admin = _headers(tokens["admin"])
    viewer = _headers(tokens["viewer"])

    run_resp = client.post(
        "/api/v1/evolution/cycles/run",
        headers=admin,
        json={
            "cycle_id": "cycle-review",
            "traces": [
                _sample_trace("t-app", domain="alpha", intent="a", lesson="Keep A"),
                _sample_trace("t-rej", domain="beta", intent="b", lesson="Keep B"),
            ],
        },
    )
    assert run_resp.status_code == 200
    proposals = run_resp.json()["proposals"]
    assert len(proposals) == 2
    first, second = proposals[0], proposals[1]

    # Approve first proposal with matching SHA-256 -> APPROVED, auto_applied=False.
    app_resp = client.post(
        f"/api/v1/evolution/proposals/{first['proposal_id']}/approve",
        headers=admin,
        json={
            "expected_sha256": first["content_sha256"],
            "reason": "Verified offline diff hash.",
        },
    )
    assert app_resp.status_code == 200
    app_body = app_resp.json()
    assert app_body["auto_applied"] is False
    assert app_body["proposal"]["status"] == "APPROVED"
    assert app_body["proposal"]["reviewed_by"] == "owner-principal"
    assert app_body["proposal"]["review_reason"] == "Verified offline diff hash."
    assert app_body["proposal"]["reviewed_at"] is not None

    # Double review fails with 409.
    assert (
        client.post(
            f"/api/v1/evolution/proposals/{first['proposal_id']}/approve",
            headers=admin,
            json={"expected_sha256": first["content_sha256"], "reason": "again"},
        ).status_code
        == 409
    )
    assert (
        client.post(
            f"/api/v1/evolution/proposals/{first['proposal_id']}/reject",
            headers=admin,
            json={"reason": "too late"},
        ).status_code
        == 409
    )

    # Reject second proposal.
    rej_resp = client.post(
        f"/api/v1/evolution/proposals/{second['proposal_id']}/reject",
        headers=admin,
        json={"reason": "Not needed this cycle."},
    )
    assert rej_resp.status_code == 200
    assert rej_resp.json()["auto_applied"] is False
    assert rej_resp.json()["proposal"]["status"] == "REJECTED"
    assert rej_resp.json()["proposal"]["reviewed_by"] == "owner-principal"

    # Unknown proposal -> 404; invalid id -> 400.
    assert (
        client.post(
            "/api/v1/evolution/proposals/prop-does-not-exist/reject",
            headers=admin,
            json={"reason": "missing"},
        ).status_code
        == 404
    )
    assert (
        client.post(
            "/api/v1/evolution/proposals/prop-does-not-exist/approve",
            headers=admin,
            json={"expected_sha256": "a" * 64, "reason": "missing"},
        ).status_code
        == 404
    )
    assert (
        client.post(
            "/api/v1/evolution/proposals/bad$id/reject",
            headers=admin,
            json={"reason": "invalid"},
        ).status_code
        == 400
    )

    # Status counts match final review outcomes.
    counts = client.get("/api/v1/evolution/status", headers=viewer).json()["counts"]
    assert counts == {
        "pending_owner_approval": 0,
        "approved": 1,
        "rejected": 1,
        "expired": 0,
        "total": 2,
    }


# ---------------------------------------------- mission worker evolution hook


def test_nightly_evolution_enabled_from_env_is_opt_in() -> None:
    assert nightly_evolution_enabled_from_env({}) is False
    assert nightly_evolution_enabled_from_env({"AZARK_NIGHTLY_EVOLUTION_ENABLED": "0"}) is False
    assert (
        nightly_evolution_enabled_from_env({"AZARK_NIGHTLY_EVOLUTION_ENABLED": "false"})
        is False
    )
    assert nightly_evolution_enabled_from_env({"AZARK_NIGHTLY_EVOLUTION_ENABLED": "1"}) is True
    assert (
        nightly_evolution_enabled_from_env({"AZARK_NIGHTLY_EVOLUTION_ENABLED": "true"})
        is True
    )
    assert (
        nightly_evolution_enabled_from_env({"AZARK_NIGHTLY_EVOLUTION_ENABLED": "YES"})
        is True
    )


@pytest.mark.asyncio
async def test_mission_worker_evolution_hook_disabled_by_default(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("AZARK_NIGHTLY_EVOLUTION_ENABLED", raising=False)
    pipeline = _CountingPipeline()
    worker = MissionWorker(
        queue_path=tmp_path / "queue.json",
        mission_executor=_RecordingExecutor(),
        observer_tick=_RecordingObserver(),
        observer_interval_seconds=0.0,
        evolution_pipeline=pipeline,
    )

    direct = await worker.maybe_run_nightly_evolution()
    assert direct["ran"] is False
    assert direct["reason"] == "disabled"
    assert direct["auto_applied"] is False

    await worker.tick_once()
    assert pipeline.calls == []


@pytest.mark.asyncio
async def test_mission_worker_evolution_hook_runs_once_per_day_and_stays_pending(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("AZARK_NIGHTLY_EVOLUTION_ENABLED", "1")
    store = FileProposalStore(tmp_path / "evo.json")
    trace = EpisodicTrace(
        trace_id="t-worker-1",
        domain="worker",
        intent="consolidate",
        outcome="success",
        lessons=["Keep nightly evolution strictly pending owner approval."],
        sensitivity="INTERNAL",
    )
    pipeline = NightlyEvolutionPipeline(
        trace_source=[trace],
        proposal_store=store,
        max_traces_per_cycle=10,
        max_proposals_per_cycle=5,
        max_runtime_seconds=10.0,
    )
    worker = MissionWorker(
        queue_path=tmp_path / "queue.json",
        mission_executor=_RecordingExecutor(),
        observer_tick=_RecordingObserver(),
        observer_interval_seconds=0.0,
        evolution_pipeline=pipeline,
    )

    # Busy tick (mission dispatched) must not run evolution on the same tick.
    worker.enqueue(_sample_spec())
    await worker.tick_once()
    assert store.list_proposals() == []
    assert worker.load_state().last_evolution_cycle_id is None

    # Idle tick runs today's nightly cycle once and leaves proposals pending.
    expected_cycle = f"nightly-{datetime.now(timezone.utc).strftime('%Y-%m-%d')}"
    await worker.tick_once()
    state = worker.load_state()
    assert state.last_evolution_cycle_id == expected_cycle
    assert state.last_evolution_error == ""
    proposals = store.list_proposals()
    assert len(proposals) == 1
    assert proposals[0].status == "PENDING_OWNER_APPROVAL"

    # Second idle tick on the same day does not re-run or duplicate proposals.
    await worker.tick_once()
    assert len(store.list_proposals()) == 1

    # Direct replay with the same cycle_id reports idempotent_replay.
    replay = await worker.maybe_run_nightly_evolution(cycle_id=expected_cycle)
    assert replay["ran"] is False
    assert replay["idempotent_replay"] is True
    assert replay["auto_applied"] is False


@pytest.mark.asyncio
async def test_mission_worker_evolution_hook_catches_exceptions_without_crashing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("AZARK_NIGHTLY_EVOLUTION_ENABLED", "true")
    failing_pipeline = _CountingPipeline(should_raise=True)
    worker = MissionWorker(
        queue_path=tmp_path / "queue.json",
        mission_executor=_RecordingExecutor(),
        observer_tick=_RecordingObserver(),
        observer_interval_seconds=0.0,
        evolution_pipeline=failing_pipeline,
    )

    summary = await worker.tick_once()
    assert summary["heartbeat_at"]
    assert summary["observer_tick_ran"] is True
    assert len(failing_pipeline.calls) == 1

    state = worker.load_state()
    assert "evolution pipeline failure" in state.last_evolution_error
    assert state.last_evolution_cycle_id is None
    assert state.last_evolution_run_at is not None

    direct = await worker.maybe_run_nightly_evolution(cycle_id="nightly-err-check")
    assert direct["ran"] is False
    assert direct["status"] == "FAILED"
    assert direct["auto_applied"] is False
    assert "evolution pipeline failure" in direct["error"]
