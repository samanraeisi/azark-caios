"""Offline Phase P3.6 tests for CognitiveAdvisoryBridge, SkillRouter/API wiring, and verifier."""

from __future__ import annotations

import hashlib
import importlib.util
import json
import math
import sys
from pathlib import Path
from typing import Any

import pytest
import yaml
from api.v1.cognitive_router import router as cognitive_router
from core.cognitive import (
    ENV_ADVISORY_MODE,
    ENV_COGD_SOCKET,
    ENV_COGD_TCP_ADDR,
    MAX_ADVISORY_BOOST,
    SESSION_ID_LEN,
    CogdClient,
    CogdCommitResult,
    CogdMemoryPrior,
    CogdUnavailableError,
    CogdWaveResult,
    CognitiveAdvisoryBridge,
    derive_session_id,
    encode_feature_vector,
    reset_advisory_bridge,
    reset_cogd_client,
    resolve_advisory_mode,
)
from core.skills.skill_compiler import SkillRouter
from fastapi import FastAPI
from fastapi.testclient import TestClient

REPO_ROOT = Path(__file__).resolve().parents[4]
SCRIPTS_DIR = REPO_ROOT / "scripts"
CI_WORKFLOW_PATH = REPO_ROOT / ".github" / "workflows" / "ci.yml"
VIEWER_KEY = "viewer-key-for-p36-advisory-test-01"


class _OfflineRaisingClient:
    """Minimal in-test stub simulating an unreachable azark-cogd daemon."""

    def __init__(self) -> None:
        self.calls = 0

    def execute_wave(self, *args: Any, **kwargs: Any) -> CogdWaveResult:
        self.calls += 1
        raise CogdUnavailableError("daemon unreachable")

    def query_memory_prior(self, *args: Any, **kwargs: Any) -> list[CogdMemoryPrior]:
        self.calls += 1
        raise CogdUnavailableError("daemon unreachable")

    def commit_verified_outcome(self, *args: Any, **kwargs: Any) -> CogdCommitResult:
        self.calls += 1
        raise CogdUnavailableError("daemon unreachable")

    def reset_session_memory(self, *args: Any, **kwargs: Any) -> Any:
        self.calls += 1
        raise CogdUnavailableError("daemon unreachable")


class _RecordingAdvisoryClient:
    """Minimal in-test client returning deterministic scores to test shadow/advisory bounds."""

    def __init__(self, node_scores: list[float], prior_score: float = 0.9) -> None:
        self._node_scores = node_scores
        self._prior_score = prior_score
        self.commit_calls = 0

    def execute_wave(self, session_id: bytes, trace_id: str, **kwargs: Any) -> CogdWaveResult:
        return CogdWaveResult(
            session_id=session_id,
            trace_id=trace_id,
            steps_executed=4,
            activated_node_ids=[0, 1],
            output_payload={},
            state_digest_hex="ab" * 32,
            node_scores=list(self._node_scores),
            panicked_nodes=[],
            budget_exhausted=False,
            budget_exhaustion_reason=None,
            estimated_memory_bytes=1024,
            elapsed_us=120,
            graph_version=1,
        )

    def query_memory_prior(self, *args: Any, **kwargs: Any) -> list[CogdMemoryPrior]:
        digest = hashlib.sha256(b"p36-test-prior").digest()
        return [
            CogdMemoryPrior(
                prior_id="prior-1",
                domain=2,
                target_node=0,
                score=self._prior_score,
                source_digest=digest,
                source_digest_hex=digest.hex(),
                summary="test advisory prior",
                read_only_advisory=True,
            )
        ]

    def commit_verified_outcome(self, *args: Any, **kwargs: Any) -> CogdCommitResult:
        self.commit_calls += 1
        return CogdCommitResult(
            accepted=True,
            applied_updates=[],
            new_graph_version=2,
            rejection_reason="",
        )


def _load_verifier_module():
    path = SCRIPTS_DIR / "verify_p36_gateway_advisory_live.py"
    spec = importlib.util.spec_from_file_location("verify_p36_gateway_advisory_live_test", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def test_encode_feature_vector_and_derive_session_id_are_deterministic() -> None:
    v1 = encode_feature_vector("Security Audit Code Review", dim=64)
    v2 = encode_feature_vector("security audit code review", dim=64)
    v_other = encode_feature_vector("database backup schedule", dim=64)
    v_empty = encode_feature_vector("   ", dim=64)

    assert len(v1) == 64
    assert v1 == v2
    assert v1 != v_other
    assert math.isclose(math.sqrt(sum(x * x for x in v1)), 1.0, rel_tol=1e-6)
    assert v_empty == [0.0] * 64

    sid_a = derive_session_id("session-alpha")
    sid_b = derive_session_id("session-beta")
    assert len(sid_a) == SESSION_ID_LEN
    assert len(sid_b) == SESSION_ID_LEN
    assert sid_a == derive_session_id("session-alpha")
    assert sid_a != sid_b


def test_resolve_advisory_mode_falls_back_safely(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(ENV_ADVISORY_MODE, raising=False)
    assert resolve_advisory_mode() == "shadow"
    assert resolve_advisory_mode("off") == "off"
    assert resolve_advisory_mode("ADVISORY") == "advisory"
    assert resolve_advisory_mode("invalid-mode") == "shadow"


def test_offline_circuit_breaker_opens_after_three_failures() -> None:
    stub = _OfflineRaisingClient()
    bridge = CognitiveAdvisoryBridge(
        client=stub,  # type: ignore[arg-type]
        mode="shadow",
        failure_threshold=3,
        cooldown_s=30.0,
    )
    candidates = ["skill_a", "skill_b", "skill_c"]

    for _ in range(3):
        res = bridge.consult_skills("check security", candidates, "sess-cb")
        assert res.available is False
        assert res.candidates == candidates
        assert res.reranked is False
        assert res.read_only_advisory is True

    calls_before_open = stub.calls
    assert calls_before_open == 3
    res_open = bridge.consult_skills("check security", candidates, "sess-cb")
    assert res_open.available is False
    assert res_open.reason == "circuit_open"
    assert res_open.candidates == candidates
    assert stub.calls == calls_before_open

    metrics = bridge.get_metrics()
    assert metrics["circuit_open"] is True
    assert metrics["consultations_total"] == 4
    assert metrics["fallbacks_total"] == 4


def test_skill_router_select_preserves_baseline_when_cogd_offline(tmp_path: Path) -> None:
    offline_client = CogdClient(socket_path=tmp_path / "offline.sock", read_timeout_s=0.05)
    try:
        off_bridge = CognitiveAdvisoryBridge(client=offline_client, mode="off")
        shadow_bridge = CognitiveAdvisoryBridge(client=offline_client, mode="shadow")
        baseline = SkillRouter(advisory_bridge=off_bridge).select("security audit code review")
        with_shadow = SkillRouter(advisory_bridge=shadow_bridge).select(
            "security audit code review", session_key="sess-offline"
        )
        assert [s.name for s in with_shadow] == [s.name for s in baseline]
        assert len(baseline) >= 1
    finally:
        offline_client.close()


def test_shadow_preserves_order_and_advisory_boost_is_bounded_and_respects_pin() -> None:
    # Choose node_scores where candidate "b" gets a stronger boost than "a"
    # so a small base-score gap can flip in advisory mode, while a large gap cannot.
    # Find index selected by blake2b for "a" and "b" with len=256.
    idx_a = int.from_bytes(hashlib.blake2b(b"alpha", digest_size=4).digest(), "big") % 256
    idx_b = int.from_bytes(hashlib.blake2b(b"beta", digest_size=4).digest(), "big") % 256
    if idx_a == idx_b:
        scores = [0.5] * 256
    else:
        scores = [0.0] * 256
        scores[idx_b] = 10.0

    stub = _RecordingAdvisoryClient(node_scores=scores, prior_score=1.0)
    shadow = CognitiveAdvisoryBridge(client=stub, mode="shadow")  # type: ignore[arg-type]
    advisory = CognitiveAdvisoryBridge(client=stub, mode="advisory")  # type: ignore[arg-type]

    candidates = ["alpha", "beta"]
    tight_scores = [0.50, 0.49]
    wide_scores = [0.90, 0.50]

    shadow_res = shadow.consult_skills(
        "test", candidates, "sess-1", base_scores=tight_scores
    )
    assert shadow_res.available is True
    assert shadow_res.candidates == ["alpha", "beta"]
    assert shadow_res.reranked is False
    assert shadow_res.boost_applied_max == 0.0
    assert shadow_res.priors_count == 1
    assert shadow_res.read_only_advisory is True

    adv_tight = advisory.consult_skills(
        "test", candidates, "sess-1", base_scores=tight_scores
    )
    assert adv_tight.available is True
    assert 0.0 <= adv_tight.boost_applied_max <= MAX_ADVISORY_BOOST
    assert set(adv_tight.candidates) == {"alpha", "beta"}
    if idx_a != idx_b:
        assert adv_tight.candidates == ["beta", "alpha"]
        assert adv_tight.reranked is True

    adv_wide = advisory.consult_skills(
        "test", candidates, "sess-1", base_scores=wide_scores
    )
    assert adv_wide.candidates == ["alpha", "beta"]
    assert adv_wide.reranked is False

    adv_pinned = advisory.consult_skills(
        "test", candidates, "sess-1", base_scores=tight_scores, user_pinned=True
    )
    assert adv_pinned.candidates == ["alpha", "beta"]
    assert adv_pinned.reranked is False
    assert adv_pinned.reason == "user_pinned"


@pytest.mark.parametrize(
    "kwargs",
    [
        {"blocked_by_policy": True},
        {"policy_clearance_id": ""},
        {"policy_clearance_id": "   "},
        {"verifier_id": ""},
        {"workflow_id": ""},
        {"reward_signal": 1.5},
        {"reward_signal": -1.5},
        {"reward_signal": float("nan")},
    ],
)
def test_record_verified_outcome_fails_closed_without_calling_rpc(kwargs: dict[str, Any]) -> None:
    stub = _RecordingAdvisoryClient(node_scores=[0.1] * 16)
    bridge = CognitiveAdvisoryBridge(client=stub, mode="shadow")  # type: ignore[arg-type]
    params: dict[str, Any] = {
        "workflow_id": "wf-test-1",
        "session_key": "sess-policy",
        "verifier_id": "verifier-1",
        "policy_clearance_id": "clearance-1",
        "reward_signal": 0.5,
        "evidence_payload": {"ok": True},
        "blocked_by_policy": False,
    }
    params.update(kwargs)

    result = bridge.record_verified_outcome(**params)
    assert result is None
    assert stub.commit_calls == 0
    assert bridge.get_metrics()["outcomes_rejected_fail_closed"] == 1


def test_cognitive_status_exposes_additive_advisory_metrics_behind_auth(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    monkeypatch.delenv(ENV_COGD_TCP_ADDR, raising=False)
    monkeypatch.setenv(ENV_COGD_SOCKET, str(tmp_path / "offline.sock"))
    monkeypatch.setenv(ENV_ADVISORY_MODE, "shadow")
    monkeypatch.setenv("AZARK_VIEWER_KEY", VIEWER_KEY)
    monkeypatch.setenv("AZARK_VIEWER_PRINCIPAL_ID", "p36-viewer")
    reset_cogd_client()
    reset_advisory_bridge()
    try:
        app = FastAPI()
        app.include_router(cognitive_router)
        client = TestClient(app, raise_server_exceptions=False)

        assert client.get("/api/v1/cognitive/status").status_code == 401
        resp = client.get(
            "/api/v1/cognitive/status",
            headers={"X-AZARK-API-KEY": VIEWER_KEY},
        )
        assert resp.status_code == 200
        payload = resp.json()
        assert payload["available"] is False
        assert payload["read_only_advisory"] is True
        assert "advisory" in payload
        advisory = payload["advisory"]
        assert advisory["mode"] == "shadow"
        for key in (
            "circuit_open",
            "consultations_total",
            "shadow_agreements",
            "advisory_reranks",
            "fallbacks_total",
            "outcomes_committed",
            "outcomes_rejected_fail_closed",
            "avg_consult_ms",
        ):
            assert key in advisory
    finally:
        reset_cogd_client()
        reset_advisory_bridge()


def test_verify_p36_live_advisory_skips_cleanly_when_gate_unset(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    monkeypatch.delenv("AZARK_RUN_P36_ADVISORY_LIVE", raising=False)
    module = _load_verifier_module()
    report_path = tmp_path / "p36_report.json"
    monkeypatch.setattr(module, "REPORT_PATH", report_path)

    assert module.main() == 0
    report = json.loads(report_path.read_text(encoding="utf-8"))
    assert report["status"] == "SKIPPED"
    assert report["gate"] == "p36_gateway_advisory"
    assert "AZARK_RUN_P36_ADVISORY_LIVE" in json.dumps(report)


def test_ci_workflow_wires_p36_advisory_suite() -> None:
    workflow = yaml.safe_load(CI_WORKFLOW_PATH.read_text(encoding="utf-8"))
    backend_job = workflow["jobs"]["backend-cross-platform"]
    run_step = next(
        step
        for step in backend_job["steps"]
        if step.get("name") == "Run offline backend and voice tests"
    )
    assert "backend/azark_backend/tests/core/test_p36_cognitive_advisory.py" in run_step["run"]


def test_consult_skills_enforces_single_shared_60ms_deadline() -> None:
    import time as _time

    seen_timeouts: dict[str, float] = {}

    class _SlowWaveClient(_RecordingAdvisoryClient):
        def __init__(self, sleep_s: float) -> None:
            super().__init__(node_scores=[0.2] * 16)
            self._sleep_s = sleep_s
            self.prior_called = False

        def execute_wave(self, session_id: bytes, trace_id: str, **kwargs: Any) -> CogdWaveResult:
            seen_timeouts["wave"] = float(kwargs["timeout_s"])
            _time.sleep(self._sleep_s)
            return super().execute_wave(session_id, trace_id, **kwargs)

        def query_memory_prior(self, *args: Any, **kwargs: Any) -> list[CogdMemoryPrior]:
            self.prior_called = True
            seen_timeouts["prior"] = float(kwargs["timeout_s"])
            return super().query_memory_prior(*args, **kwargs)

    # Partial consumption: query_memory_prior receives strictly less than the full 60ms budget.
    partial_client = _SlowWaveClient(sleep_s=0.025)
    bridge = CognitiveAdvisoryBridge(
        client=partial_client,  # type: ignore[arg-type]
        mode="shadow",
        consult_timeout_s=0.06,
    )
    res = bridge.consult_skills("check budget", ["alpha", "beta"], "sess-budget")
    assert res.available is True
    assert partial_client.prior_called is True
    assert 0.0 < seen_timeouts["wave"] <= 0.06
    assert 0.0 < seen_timeouts["prior"] < seen_timeouts["wave"]

    # Budget exhaustion: query_memory_prior is skipped and bridge fails closed.
    seen_timeouts.clear()
    exhaust_client = _SlowWaveClient(sleep_s=0.075)
    bridge_exhaust = CognitiveAdvisoryBridge(
        client=exhaust_client,  # type: ignore[arg-type]
        mode="shadow",
        consult_timeout_s=0.06,
    )
    res_timeout = bridge_exhaust.consult_skills("over budget", ["alpha", "beta"], "sess-budget")
    assert res_timeout.available is False
    assert exhaust_client.prior_called is False
    assert "budget exhausted" in res_timeout.reason
    assert res_timeout.candidates == ["alpha", "beta"]


def test_reset_session_forwards_and_fails_closed() -> None:
    calls: list[tuple[bytes, str]] = []

    class _ResetClient:
        def reset_session_memory(self, session_id: bytes, reason: str = "reset", timeout_s: float = 0.06):
            calls.append((session_id, reason))
            return type("ResetRes", (), {"cleared": True})()

    bridge = CognitiveAdvisoryBridge(client=_ResetClient(), mode="shadow")  # type: ignore[arg-type]
    assert bridge.reset_session("sess-reset-1", reason="cleanup") is True
    assert calls == [(derive_session_id("sess-reset-1"), "cleanup")]

    # Mode off never calls RPC.
    calls.clear()
    bridge_off = CognitiveAdvisoryBridge(client=_ResetClient(), mode="off")  # type: ignore[arg-type]
    assert bridge_off.reset_session("sess-reset-1") is False
    assert calls == []

    # Offline failure falls back cleanly to False without raising.
    offline = _OfflineRaisingClient()
    bridge_err = CognitiveAdvisoryBridge(client=offline, mode="shadow")  # type: ignore[arg-type]
    assert bridge_err.reset_session("sess-reset-2") is False
    assert bridge_err.get_metrics()["fallbacks_total"] == 1


def test_skill_router_select_advisory_mode_respects_user_pinned() -> None:
    from core.skills.loader import SkillDefinition, SkillRegistry

    registry = SkillRegistry([])
    registry._skills = {
        "skill_one": SkillDefinition(
            name="skill_one",
            description="alpha task",
            tiers=["agent"],
            domains=["general"],
            triggers=["deploy"],
            priority=50,
            phase="implementation",
            conflict_group="",
            body="deploy one",
        ),
        "skill_two": SkillDefinition(
            name="skill_two",
            description="beta task",
            tiers=["agent"],
            domains=["general"],
            triggers=["deploy"],
            priority=50,
            phase="implementation",
            conflict_group="",
            body="deploy two",
        ),
    }

    idx_one = int.from_bytes(hashlib.blake2b(b"skill_one", digest_size=4).digest(), "big") % 256
    idx_two = int.from_bytes(hashlib.blake2b(b"skill_two", digest_size=4).digest(), "big") % 256
    scores = [0.0] * 256
    scores[idx_two] = 10.0

    stub = _RecordingAdvisoryClient(node_scores=scores, prior_score=1.0)
    advisory = CognitiveAdvisoryBridge(client=stub, mode="advisory")  # type: ignore[arg-type]
    router = SkillRouter(registry=registry, advisory_bridge=advisory, max_active=2)

    # Unpinned advisory run respects bounded boost and returns only permitted candidates.
    selected = router.select("deploy", session_key="sess-sr")
    assert {s.name for s in selected} == {"skill_one", "skill_two"}
    assert router.last_advisory_result is not None
    assert router.last_advisory_result.boost_applied_max <= MAX_ADVISORY_BOOST
    if idx_one != idx_two:
        assert [s.name for s in selected] == ["skill_two", "skill_one"]

    # user_pinned=True preserves exact baseline priority/name order.
    pinned = router.select("deploy", session_key="sess-sr", user_pinned=True)
    assert [s.name for s in pinned] == ["skill_one", "skill_two"]
    assert router.last_advisory_result is not None
    assert router.last_advisory_result.reranked is False
    assert router.last_advisory_result.reason == "user_pinned"


def test_nexus_gateway_submit_emits_event_and_records_outcomes_fail_closed() -> None:
    import asyncio
    from types import SimpleNamespace

    from nexus.application.gateway import NexusGateway

    events: list[Any] = []

    class _FakeEventBus:
        async def publish(self, event: Any) -> None:
            events.append(event)

    class _FakeHermes:
        def __init__(self, result: dict[str, Any]) -> None:
            self._result = result

        async def process_request(self, instruction: str, context: Any) -> dict[str, Any]:
            return self._result

    stub = _RecordingAdvisoryClient(node_scores=[0.4] * 32, prior_score=0.8)
    bridge = CognitiveAdvisoryBridge(client=stub, mode="shadow")  # type: ignore[arg-type]

    gw = object.__new__(NexusGateway)
    gw.advisory_bridge = bridge
    gw.agent_registry = SimpleNamespace(_agents={"dev": object(), "ops": object()})
    gw.event_bus = _FakeEventBus()

    # Allowed verified outcome -> emits cognitive.advisory.evaluated and commits outcome.
    gw.hermes = _FakeHermes(
        {
            "status": "completed",
            "policy_clearance_id": "clr-allow-1",
            "verifier_id": "unit-verifier",
            "reward_signal": 0.9,
        }
    )
    out_ok = asyncio.run(gw.submit("run safe task", {"session_id": "sess-gw-1"}))
    assert out_ok["status"] == "completed"
    assert len(events) == 1
    assert events[0].type == "cognitive.advisory.evaluated"
    assert events[0].data["read_only_advisory"] is True
    assert events[0].data["available"] is True
    assert stub.commit_calls == 1
    assert bridge.get_metrics()["outcomes_committed"] == 1

    # PolicyGate-blocked outcome -> emits event but strictly rejects commit client-side.
    gw.hermes = _FakeHermes(
        {
            "status": "denied",
            "blocked_by_policy": True,
            "policy_clearance_id": "clr-ignored",
            "verifier_id": "policy-gate",
            "reward_signal": -1.0,
        }
    )
    out_denied = asyncio.run(gw.submit("blocked task", {"session_id": "sess-gw-2"}))
    assert out_denied["status"] == "denied"
    assert len(events) == 2
    assert stub.commit_calls == 1
    assert bridge.get_metrics()["outcomes_rejected_fail_closed"] == 1
