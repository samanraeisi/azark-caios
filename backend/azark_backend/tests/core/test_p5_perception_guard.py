from dataclasses import replace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from api.v1.perception_router import router as perception_router
from core.perception.perception_guard import (
    ObservationDeniedError,
    ObservationRateLimitError,
    PerceptionAuditLedger,
    PerceptionGuard,
    get_perception_guard,
    reset_perception_guard,
    set_perception_guard,
)
from core.security.api_auth import (
    ENV_ADMIN_KEY,
    ENV_OPERATOR_KEY,
    ENV_VIEWER_KEY,
)
from core.security.ifc import (
    Confidentiality,
    IFCRuntimeGuard,
    Integrity,
)


VIEWER_TOKEN = "viewer-credential-9911-perception"
OPERATOR_TOKEN = "operator-credential-8822-perception"
ADMIN_TOKEN = "admin-credential-7733-perception"


@pytest.fixture()
def auth_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(ENV_VIEWER_KEY, VIEWER_TOKEN)
    monkeypatch.setenv(ENV_OPERATOR_KEY, OPERATOR_TOKEN)
    monkeypatch.setenv(ENV_ADMIN_KEY, ADMIN_TOKEN)


@pytest.fixture()
def client(auth_env: None) -> TestClient:
    app = FastAPI()
    app.include_router(perception_router)
    return TestClient(app)


def _headers(token: str) -> dict[str, str]:
    return {"X-AZARK-API-KEY": token}


def _provider(*, actor_id: str, purpose: str, extra: dict) -> dict[str, str]:
    return {"message": "observed", "purpose": purpose}


def test_default_off_denies_and_records_hash_chained_decision():
    guard = PerceptionGuard(
        providers={"window": _provider},
        provider_resolver=lambda _: None,
    )

    with pytest.raises(ObservationDeniedError):
        guard.observe(kind="window", actor_id="operator-1", purpose="context")

    entries = guard.ledger.recent()
    assert entries[-1].decision == "DENY"
    assert entries[-1].reason == "guard_disabled"
    assert guard.ledger.verify_chain() is True
    assert guard.status_snapshot()["denied_count"] == 1


def test_kill_switch_blocks_enabled_guard_and_release_restores_observation():
    guard = PerceptionGuard(
        enabled=True,
        providers={"window": _provider},
        provider_resolver=lambda _: None,
    )
    guard.engage_kill_switch("admin-1", "privacy incident")

    with pytest.raises(ObservationDeniedError):
        guard.observe(kind="window", actor_id="operator-1", purpose="context")

    guard.release_kill_switch("admin-1", "incident resolved")
    result = guard.observe(kind="window", actor_id="operator-1", purpose="context")

    assert result["result"]["message"] == "observed"
    assert guard.status_snapshot()["kill_switch_engaged"] is False
    assert guard.ledger.verify_chain() is True


def test_screen_observation_requires_explicit_consent():
    guard = PerceptionGuard(
        enabled=True,
        providers={"screen": _provider},
        provider_resolver=lambda _: None,
    )

    with pytest.raises(ObservationDeniedError):
        guard.observe(kind="screen", actor_id="operator-1", purpose="screen check")
    assert guard.ledger.recent()[-1].reason == "screen_consent_required"


def test_rate_limit_uses_injected_monotonic_clock():
    now = [20.0]
    guard = PerceptionGuard(
        enabled=True,
        providers={"window": _provider},
        provider_resolver=lambda _: None,
        max_observations_per_minute=1,
        clock=lambda: now[0],
    )
    guard.observe(kind="window", actor_id="operator-1", purpose="first")

    with pytest.raises(ObservationRateLimitError):
        guard.observe(kind="window", actor_id="operator-1", purpose="second")

    now[0] += 60.1
    assert guard.observe(kind="window", actor_id="operator-1", purpose="third")
    assert guard.ledger.recent()[-2].reason == "rate_limit_exceeded"


def test_ledger_detects_entry_tampering(tmp_path):
    ledger = PerceptionAuditLedger(tmp_path / "perception.jsonl")
    original = ledger.append(
        actor_id="operator-1",
        action="observe_window",
        decision="ALLOW",
        reason="test",
    )
    ledger._entries[0] = replace(original, reason="tampered")

    assert ledger.verify_chain() is False


def test_ledger_persists_and_reloads_jsonl(tmp_path):
    path = tmp_path / "perception.jsonl"
    original = PerceptionAuditLedger(path)
    original.append(
        actor_id="admin-1",
        action="enable",
        decision="ALLOW",
        reason="approved",
    )

    loaded = PerceptionAuditLedger(path)
    assert loaded.verify_chain() is True
    assert loaded.recent()[0].reason == "approved"


def test_router_authentication_fails_closed_for_admin_controls(
    client: TestClient,
    auth_env: None,
):
    kill_body = {"engage": True, "reason": "test"}
    observe_body = {"kind": "window", "purpose": "test"}

    assert client.post("/api/v1/perception/kill-switch", json=kill_body).status_code == 401
    assert client.post("/api/v1/perception/observe", json=observe_body).status_code == 401
    assert (
        client.post(
            "/api/v1/perception/kill-switch",
            json=kill_body,
            headers=_headers(VIEWER_TOKEN),
        ).status_code
        == 403
    )
    assert (
        client.post(
            "/api/v1/perception/observe",
            json=observe_body,
            headers=_headers(VIEWER_TOKEN),
        ).status_code
        == 403
    )


def test_router_disabled_observe_returns_403_and_audit_is_readable(
    client: TestClient,
    auth_env: None,
):
    guard = PerceptionGuard(enabled=False, provider_resolver=lambda _: None)
    set_perception_guard(guard)
    try:
        response = client.post(
            "/api/v1/perception/observe",
            json={"kind": "window", "purpose": "test"},
            headers=_headers(ADMIN_TOKEN),
        )
        assert response.status_code == 403
        audit_response = client.get(
            "/api/v1/perception/audit",
            headers=_headers(VIEWER_TOKEN),
        )
        assert audit_response.status_code == 200
        body = audit_response.json()
        assert body["chain_valid"] is True
        assert body["entries"][-1]["decision"] == "DENY"
    finally:
        reset_perception_guard()


def test_optional_ifc_integration_records_untrusted_lineage():
    ifc_guard = IFCRuntimeGuard()
    guard = PerceptionGuard(
        enabled=True,
        providers={"window": _provider},
        provider_resolver=lambda _: None,
        ifc_guard=ifc_guard,
    )

    observation = guard.observe(kind="window", actor_id="operator-1", purpose="context")

    node = ifc_guard.lineage.get_node(observation["lineage_node_id"])
    assert node is not None
    assert node.label.integrity == Integrity.UNTRUSTED_EXTERNAL
    assert node.label.confidentiality == Confidentiality.PRIVATE
    assert node.operation == "perception.observe.window"


def test_status_snapshot_reports_provider_configuration():
    guard = PerceptionGuard(
        enabled=True,
        providers={"window": _provider},
        provider_resolver=lambda kind: _provider if kind == "screen" else None,
    )

    snapshot = guard.status_snapshot()
    assert snapshot["providers_configured"] == {
        "window": True,
        "accessibility": False,
        "screen": True,
    }
    assert snapshot["chain_valid"] is True
    assert get_perception_guard() is not guard
