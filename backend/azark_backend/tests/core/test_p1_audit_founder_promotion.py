from __future__ import annotations

import base64
from datetime import datetime, timedelta, timezone
from pathlib import Path
from uuid import uuid4

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from fastapi import FastAPI
from fastapi.testclient import TestClient

import api.v1.distillation_lifecycle_router as lifecycle_router_module
from api.v1.distillation_lifecycle_router import router
from core.distillation.evaluator import (
    EvaluationSummary,
    StudentPromotionRegistry,
    _passes_promotion_gate,
)
from core.security.api_auth import (
    ENV_ADMIN_KEY,
    ENV_OPERATOR_KEY,
    ENV_VIEWER_KEY,
)
from core.security.execution_context import TrustedExecutionRegistry
from core.security.founder_gate import (
    FounderApprovalArtifact,
    FounderGate,
)

ADMIN_TOKEN = "admin-credential-7733-promotion-tests"
OPERATOR_TOKEN = "operator-credential-8822-promotion-tests"
VIEWER_TOKEN = "viewer-credential-9911-promotion-tests"
FOUNDER_ID = "founder-promotion-tests"


def _record_valid_evaluation(registry: StudentPromotionRegistry, eval_id: str) -> None:
    registry.record_evaluation(
        EvaluationSummary(
            eval_id=eval_id,
            created_at=datetime.now(timezone.utc).isoformat(),
            candidate_model="candidate-model:v2",
            baseline_model="base-model:v1",
            candidate_score=0.95,
            baseline_score=0.90,
            delta=0.05,
            passed_gate=_passes_promotion_gate(0.95, 0.90, 1.0),
            requires_owner_approval=True,
            suite_scores={"security_guard": {"candidate": 1.0, "baseline": 1.0}},
            details=[],
            employee_role="engineer",
            training_manifest_sha256="a" * 64,
            dataset_digest="b" * 64,
        )
    )


def _sign_artifact(
    private_key: Ed25519PrivateKey,
    bindings: dict,
    *,
    expires_at: datetime | None = None,
) -> dict:
    now = datetime.now(timezone.utc)
    unsigned = FounderApprovalArtifact(
        grant_id=uuid4(),
        founder_id=FOUNDER_ID,
        action=bindings["action"],
        target_scope=bindings["target_scope"],
        action_fingerprint=bindings["action_fingerprint"],
        manifest_hash=bindings["manifest_hash"],
        issued_at=now - timedelta(minutes=1),
        expires_at=expires_at or now + timedelta(minutes=5),
        signature=base64.b64encode(b"placeholder").decode("ascii"),
    )
    signed = unsigned.model_copy(
        update={"signature": base64.b64encode(private_key.sign(unsigned.signing_payload())).decode("ascii")}
    )
    return signed.model_dump(mode="json")


def _make_client(
    registry: StudentPromotionRegistry,
    gate: FounderGate,
    monkeypatch: pytest.MonkeyPatch,
) -> TestClient:
    app = FastAPI()
    app.state.founder_gate = gate
    app.include_router(router)
    monkeypatch.setattr(lifecycle_router_module, "_get_registry", lambda: registry)
    return TestClient(app)


@pytest.fixture()
def auth_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(ENV_ADMIN_KEY, ADMIN_TOKEN)
    monkeypatch.setenv(ENV_OPERATOR_KEY, OPERATOR_TOKEN)
    monkeypatch.setenv(ENV_VIEWER_KEY, VIEWER_TOKEN)


def _headers(token: str) -> dict[str, str]:
    return {"X-AZARK-API-KEY": token}


def _new_gate() -> tuple[Ed25519PrivateKey, FounderGate]:
    private_key = Ed25519PrivateKey.generate()
    return private_key, FounderGate(
        TrustedExecutionRegistry(":memory:"),
        private_key.public_key(),
        FOUNDER_ID,
    )


def test_boolean_owner_approval_is_not_authority_for_operator_or_admin(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    auth_env: None,
):
    registry = StudentPromotionRegistry(tmp_path / "registry.json")
    eval_id = "eval-boolean-only"
    _record_valid_evaluation(registry, eval_id)
    _, gate = _new_gate()
    client = _make_client(registry, gate, monkeypatch)

    promote_body = {"eval_id": eval_id, "owner_approved": True}
    rollback_body = {"owner_approved": True}
    for path, body in (
        ("/api/v1/distillation/promote", promote_body),
        ("/api/v1/distillation/rollback", rollback_body),
    ):
        assert client.post(path, json=body, headers=_headers(OPERATOR_TOKEN)).status_code == 403
        assert client.post(path, json=body, headers=_headers(ADMIN_TOKEN)).status_code == 403


def test_valid_founder_promotion_grant_is_bound_and_single_use(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    auth_env: None,
):
    registry = StudentPromotionRegistry(tmp_path / "registry.json")
    eval_id = "eval-founder-promotion"
    _record_valid_evaluation(registry, eval_id)
    private_key, gate = _new_gate()
    client = _make_client(registry, gate, monkeypatch)
    bindings = registry.promotion_bindings(eval_id)
    assert bindings["action"] == "distillation_promote"
    assert bindings["arguments"]["candidate_model_digest"] == bindings["candidate_model_digest"]
    assert bindings["arguments"]["base_model_digest"] == bindings["base_model_digest"]
    assert bindings["arguments"]["eval_record_id"] == eval_id
    assert bindings["arguments"]["training_manifest_sha256"] == "a" * 64
    assert bindings["arguments"]["dataset_digest"] == "b" * 64
    assert bindings["arguments"]["runtime_target"] == "student_registry.active_student"
    body = {
        "eval_id": eval_id,
        "owner_approved": True,
        "founder_artifact": _sign_artifact(private_key, bindings),
    }

    response = client.post(
        "/api/v1/distillation/promote",
        json=body,
        headers=_headers(ADMIN_TOKEN),
    )
    assert response.status_code == 200
    assert response.json()["founder_verified"] is True
    replay = client.post(
        "/api/v1/distillation/promote",
        json=body,
        headers=_headers(ADMIN_TOKEN),
    )
    assert replay.status_code == 403


def test_valid_founder_rollback_grant_is_bound_and_single_use(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    auth_env: None,
):
    registry = StudentPromotionRegistry(tmp_path / "registry.json")
    eval_id = "eval-founder-rollback"
    _record_valid_evaluation(registry, eval_id)
    private_key, gate = _new_gate()
    promo_bindings = registry.promotion_bindings(eval_id)
    registry.promote(
        eval_id,
        founder_gate=gate,
        founder_artifact=_sign_artifact(private_key, promo_bindings),
    )
    client = _make_client(registry, gate, monkeypatch)
    rollback_bindings = registry.rollback_bindings()
    assert rollback_bindings["action"] == "distillation_rollback"
    assert rollback_bindings["arguments"]["eval_record_id"] == eval_id
    body = {
        "founder_artifact": _sign_artifact(private_key, rollback_bindings),
    }

    response = client.post(
        "/api/v1/distillation/rollback",
        json=body,
        headers=_headers(ADMIN_TOKEN),
    )
    assert response.status_code == 200
    assert response.json()["founder_verified"] is True
    replay = client.post(
        "/api/v1/distillation/rollback",
        json=body,
        headers=_headers(ADMIN_TOKEN),
    )
    assert replay.status_code == 403


def test_candidate_action_runtime_target_and_expiry_tampering_fail_closed(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    auth_env: None,
):
    registry = StudentPromotionRegistry(tmp_path / "registry.json")
    eval_id = "eval-founder-tamper"
    _record_valid_evaluation(registry, eval_id)
    private_key, gate = _new_gate()
    client = _make_client(registry, gate, monkeypatch)
    bindings = registry.promotion_bindings(eval_id)
    valid_artifact = _sign_artifact(private_key, bindings)

    candidate_tamper = client.post(
        "/api/v1/distillation/promote",
        json={
            "eval_id": eval_id,
            "candidate_model_digest": "0" * 64,
            "founder_artifact": valid_artifact,
        },
        headers=_headers(ADMIN_TOKEN),
    )
    assert candidate_tamper.status_code == 403

    runtime_target_tamper = client.post(
        "/api/v1/distillation/promote",
        json={
            "eval_id": eval_id,
            "runtime_target": "another-runtime",
            "founder_artifact": valid_artifact,
        },
        headers=_headers(ADMIN_TOKEN),
    )
    assert runtime_target_tamper.status_code == 403

    action_tamper = client.post(
        "/api/v1/distillation/rollback",
        json={"founder_artifact": valid_artifact},
        headers=_headers(ADMIN_TOKEN),
    )
    assert action_tamper.status_code == 403

    expired_artifact = _sign_artifact(
        private_key,
        bindings,
        expires_at=datetime.now(timezone.utc) - timedelta(seconds=1),
    )
    expired = client.post(
        "/api/v1/distillation/promote",
        json={"eval_id": eval_id, "founder_artifact": expired_artifact},
        headers=_headers(ADMIN_TOKEN),
    )
    assert expired.status_code == 403
