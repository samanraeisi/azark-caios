"""Wave 0 Audit Hardening Regression Tests (AZK-R02, AZK-R03, AZK-R10, AZK-R18)."""

from pathlib import Path
from uuid import UUID

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

from api.v1.codebase_graph_router import (
    _resolve_safe_workspace_file,
    router as codebase_router,
)
from api.v1.hardware_router import HardwareApplyRequest, router as hardware_router
from core.llm.rahc_schemas import ActionRisk, CognitiveComplexity, OperationalPath, ResourceState, TaskImpact
from core.llm.router import ModelRouter
from core.security.api_auth import AuthPrincipal, Role
from core.security.execution_context import (
    ApprovalSource,
    TrustedExecutionRegistry,
    generate_action_fingerprint,
)
from core.security.policy_gate import ExecutionProfile, PendingApprovalStore, PolicyGate


class _BrokenGovernor:
    def get_resource_state(self):
        raise RuntimeError("NVML telemetry socket offline")


class _InvalidGovernor:
    def get_resource_state(self):
        return "CORRUPTED_STATE"


def test_azk_r10_router_fails_closed_on_governor_error():
    router = ModelRouter(resource_governor=_BrokenGovernor())
    assert router._resolve_resource_state() == ResourceState.UNAVAILABLE
    res = router.evaluate_task(
        complexity=CognitiveComplexity.HIGH,
        task_impact=TaskImpact.CRITICAL,
        action_risk=ActionRisk.LOW,
    )
    assert res.selected_route != OperationalPath.D3_DEEP_WORKER


def test_azk_r10_router_fails_closed_on_invalid_governor_payload():
    router = ModelRouter(resource_governor=_InvalidGovernor())
    assert router._resolve_resource_state() == ResourceState.UNAVAILABLE


def test_azk_r02_single_use_grant_consumed_at_write_boundary(tmp_path: Path):
    reg = TrustedExecutionRegistry()
    gate = PolicyGate(registry=reg, store=PendingApprovalStore())
    target = tmp_path / "sample.py"
    target.write_text("x = 1\n", encoding="utf-8")

    ctx = gate.evaluate_autonomous_sandbox_trust(
        tool_name="sandbox_apply_patch",
        arguments={"file_path": "sample.py"},
        workspace_root=str(tmp_path),
        task_id="mission-1",
        action_id="apply-patch",
        current_branch="azark/nightly-test",
        gpu_temp_override_c=55.0,
    )
    assert ctx is not None

    ok1, err1 = ctx.verify_authorization("sandbox_apply_patch", {"file_path": "sample.py"})
    assert ok1 is True and err1 is None

    # Replay of same single-use grant MUST fail closed
    ok2, err2 = ctx.verify_authorization("sandbox_apply_patch", {"file_path": "sample.py"})
    assert ok2 is False
    assert err2 is not None


def test_azk_r18_keystore_and_jks_blocked_in_codebase_and_policy(tmp_path: Path):
    for secret_name in ("debug.keystore", "release.jks", "prod.p12", "cert.pfx"):
        with pytest.raises(HTTPException) as exc_info:
            _resolve_safe_workspace_file(secret_name, tmp_path)
        assert exc_info.value.status_code == 403

    gate = PolicyGate(registry=TrustedExecutionRegistry(), store=PendingApprovalStore())
    ctx = gate.evaluate_autonomous_sandbox_trust(
        tool_name="read_file",
        arguments={"file_path": "debug.keystore"},
        workspace_root=str(tmp_path),
        task_id="mission-sec",
        action_id="read-1",
        current_branch="azark/nightly-sec",
        gpu_temp_override_c=55.0,
    )
    assert ctx is None


def test_azk_r03_hardware_apply_defaults_deny_sudo_and_blocks_operator_sudo():
    req = HardwareApplyRequest(action="snapshot")
    assert req.allow_sudo is False

    app = FastAPI()
    app.include_router(hardware_router)
    from api.v1 import hardware_router as hw_mod

    app.dependency_overrides[hw_mod.OPERATOR_AUTH] = lambda: AuthPrincipal(
        actor="op-tester", role=Role.OPERATOR, credential_source="test"
    )
    client = TestClient(app)

    resp = client.post("/api/v1/hardware/apply", json={"action": "snapshot", "allow_sudo": True})
    assert resp.status_code == 403
    assert "ADMIN" in resp.json()["detail"]


def test_azk_r03_codebase_edit_consumes_policy_grant(tmp_path: Path, monkeypatch):
    app = FastAPI()
    app.include_router(codebase_router)
    from api.v1 import codebase_graph_router as cg_mod

    reg = TrustedExecutionRegistry()
    gate = PolicyGate(registry=reg, store=PendingApprovalStore())
    app.state.policy_gate = gate
    principal = AuthPrincipal(
        actor="op-editor", role=Role.OPERATOR, credential_source="test"
    )
    app.dependency_overrides[cg_mod.OPERATOR_AUTH] = lambda: principal
    monkeypatch.setenv("AZARK_WORKSPACE_ROOT", str(tmp_path))
    edit_args = {
        "file_path": "hello.py",
        "content": "print(42)\n",
        "actor": principal.actor,
        "role": principal.role.name,
        "operation": "codebase_edit",
    }
    task_id = f"codebase-edit:{principal.actor}:{principal.role.name}"
    action_id = "wave0-edit"
    grant = reg.issue_grant(
        tool_name="write_file",
        task_id=task_id,
        action_id=action_id,
        fingerprint=generate_action_fingerprint(task_id, action_id, "write_file", edit_args),
        source=ApprovalSource.USER_CLI,
        target_path="hello.py",
    )

    client = TestClient(app)
    resp = client.post(
        "/api/v1/codebase/edit",
        json={
            "file_path": "hello.py",
            "content": "print(42)\n",
            "approval_grant_id": str(grant.grant_id),
        },
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["status"] == "saved"
    assert body.get("grant_id")
    assert (tmp_path / "hello.py").read_text(encoding="utf-8") == "print(42)\n"

    # Confirm grant was actually consumed in the registry
    from uuid import UUID
    consumed_grant = reg.get_grant(UUID(body["grant_id"]))
    assert consumed_grant is not None
    assert consumed_grant.is_consumed is True


def test_azk_r04_r05_r06_docker_compose_loopback_auth_and_dbs():
    compose_text = (Path(__file__).resolve().parents[2] / "docker-compose.yml").read_text(encoding="utf-8")
    assert "dev_secret_edge_token_2026" not in compose_text
    assert "USE_DOCKER_DBS=${USE_DOCKER_DBS:-true}" in compose_text
    for key in ("AZARK_VIEWER_KEY", "AZARK_API_KEY", "AZARK_ADMIN_KEY", "EDGE_AUTH_TOKEN"):
        assert key in compose_text
    for line in compose_text.splitlines():
        stripped = line.strip()
        if stripped.startswith('- "') and ":" in stripped and any(c.isdigit() for c in stripped):
            assert stripped.startswith('- "127.0.0.1:'), f"Non-loopback port bind found: {stripped}"


def test_azk_r07_run_azark_has_no_blind_kills():
    run_script = (Path(__file__).resolve().parents[4] / "run_azark.sh").read_text(encoding="utf-8")
    assert "fuser -k" not in run_script
    assert "pkill -9" not in run_script


def test_azk_r12_event_redaction_scrubs_secrets_and_preserves_telemetry():
    from core.security.redaction import REDACTED, redact_sensitive_data

    payload = {
        "task_id": "t-123",
        "api_key": "super-secret-key-999",
        "nested": {
            "Authorization": "Bearer abcdefghijklmnop1234",
            "db_url": "postgresql://azark_user:my_db_pass@localhost:5432/azark_db",
            "pem": "-----BEGIN PRIVATE KEY-----\nMIIE...\n-----END PRIVATE KEY-----",
            "status": "healthy",
        },
    }
    safe = redact_sensitive_data(payload)
    assert safe["task_id"] == "t-123"
    assert safe["api_key"] == REDACTED
    assert safe["nested"]["Authorization"] == REDACTED
    assert "my_db_pass" not in safe["nested"]["db_url"]
    assert REDACTED in safe["nested"]["db_url"]
    assert "MIIE" not in safe["nested"]["pem"]
    assert safe["nested"]["status"] == "healthy"
