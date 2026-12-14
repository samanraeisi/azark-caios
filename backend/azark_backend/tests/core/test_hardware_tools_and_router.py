"""Tests for HardwareTelemetryTool, HardwareControlTool, and /api/v1/hardware RBAC router."""

from __future__ import annotations

from fastapi import FastAPI
from fastapi.testclient import TestClient

from api.v1.hardware_router import OPERATOR_AUTH, READ_AUTH, router as hardware_router
from core.security.api_auth import AuthPrincipal, Role
from core.security.execution_context import (
    ApprovalSource,
    TrustedExecutionContext,
    TrustedExecutionRegistry,
    generate_action_fingerprint,
)
from core.security.policy_gate import ExecutionProfile, PendingApprovalStore, PolicyGate
from core.tools.hardware_tools import HardwareControlTool, HardwareTelemetryTool


def _client_for_role(role: Role) -> TestClient:
    app = FastAPI()
    app.include_router(hardware_router)
    principal = AuthPrincipal(role=role, actor=f"test-{role.name.lower()}", credential_source="test")
    app.dependency_overrides[READ_AUTH] = lambda: principal
    app.dependency_overrides[OPERATOR_AUTH] = lambda: principal
    return TestClient(app)


def test_hardware_telemetry_tool_live():
    tool = HardwareTelemetryTool()
    res = tool._run(include_capabilities=True)
    assert res.success is True
    assert res.data["engine"] == "azark-hwctl-rust"
    assert "nvidia" in res.data and "amd_igpu" in res.data and "zram" in res.data
    assert set(res.data["capability_profiles"].keys()) == {
        "AUTONOMOUS_SANDBOX",
        "OPERATOR_REALTIME",
        "INTERACTIVE_ADMIN",
    }


def test_hardware_control_tool_profile_ceilings():
    tool = HardwareControlTool()

    # Autonomous allows snapshot & safe set_process_nice (non-negative), blocks amd_dpm
    ok_snap = tool._run(action="snapshot", profile=ExecutionProfile.AUTONOMOUS_SANDBOX.value)
    assert ok_snap.success is True

    denied_amd = tool._run(
        action="amd_dpm",
        value="high",
        profile=ExecutionProfile.AUTONOMOUS_SANDBOX.value,
    )
    assert denied_amd.success is False
    assert "exceeds capability ceiling" in (denied_amd.error_message or "")

    # Operator blocks Admin-only drop_caches & nvidia_power_limit
    denied_op = tool._run(
        action="nvidia_power_limit",
        value="45",
        profile=ExecutionProfile.OPERATOR_REALTIME.value,
    )
    assert denied_op.success is False

    # Operator & Admin reject out-of-bounds nice priorities
    bad_nice = tool._run(
        action="set_process_nice",
        value="-10",
        profile=ExecutionProfile.OPERATOR_REALTIME.value,
    )
    assert bad_nice.success is False


def test_hardware_router_rbac_enforcement():
    op_client = _client_for_role(Role.OPERATOR)
    snap_res = op_client.get("/api/v1/hardware/snapshot")
    assert snap_res.status_code == 200
    assert snap_res.json()["hardware"]["engine"] == "azark-hwctl-rust"

    caps_res = op_client.get("/api/v1/hardware/capabilities")
    assert caps_res.status_code == 200
    assert caps_res.json()["caller_profile"] == "OPERATOR_REALTIME"

    # Operator cannot execute ADMIN-only cpu_governor via REST
    blocked_res = op_client.post(
        "/api/v1/hardware/apply",
        json={"action": "cpu_governor", "value": "performance", "allow_sudo": False},
    )
    assert blocked_res.status_code == 403

    # Admin gets INTERACTIVE_ADMIN profile ceiling
    admin_client = _client_for_role(Role.ADMIN)
    admin_caps = admin_client.get("/api/v1/hardware/capabilities")
    assert admin_caps.status_code == 200
    assert admin_caps.json()["caller_profile"] == "INTERACTIVE_ADMIN"
    ok_admin_snap = admin_client.post(
        "/api/v1/hardware/apply",
        json={"action": "snapshot", "allow_sudo": False},
    )
    assert ok_admin_snap.status_code == 200


def test_hardware_state_changes_require_bound_single_use_grants():
    principal = AuthPrincipal(
        role=Role.OPERATOR,
        actor="grant-operator",
        credential_source="test",
    )
    registry = TrustedExecutionRegistry()
    gate = PolicyGate(registry=registry, store=PendingApprovalStore())
    app = FastAPI()
    app.include_router(hardware_router)
    app.state.policy_gate = gate
    app.dependency_overrides[OPERATOR_AUTH] = lambda: principal
    client = TestClient(app)
    endpoint = "/api/v1/hardware/apply"
    request_args = {
        "action": "cpu_epp",
        "value": "performance",
        "pid": None,
        "allow_sudo": False,
        "profile": ExecutionProfile.OPERATOR_REALTIME.value,
    }
    task_id = f"hardware-apply:{principal.actor}:{principal.role.name}"

    missing = client.post(endpoint, json={"action": "cpu_epp", "value": "performance"})
    assert missing.status_code == 403

    mismatch_action = "hardware-mismatched-target"
    mismatch = registry.issue_grant(
        tool_name="hardware_control",
        task_id=task_id,
        action_id=mismatch_action,
        fingerprint=generate_action_fingerprint(
            task_id,
            mismatch_action,
            "hardware_control",
            request_args,
        ),
        source=ApprovalSource.USER_CLI,
        target_path="hardware:amd_dpm",
    )
    mismatched_response = client.post(
        endpoint,
        json={
            "action": "cpu_epp",
            "value": "performance",
            "approval_grant_id": str(mismatch.grant_id),
        },
    )
    assert mismatched_response.status_code == 403
    assert registry.get_grant(mismatch.grant_id).is_consumed is False

    different_value_args = {**request_args, "value": "powersave"}
    different_value_action = "hardware-mismatched-parameters"
    different_value_grant = registry.issue_grant(
        tool_name="hardware_control",
        task_id=task_id,
        action_id=different_value_action,
        fingerprint=generate_action_fingerprint(
            task_id,
            different_value_action,
            "hardware_control",
            different_value_args,
        ),
        source=ApprovalSource.USER_CLI,
        target_path="hardware:cpu_epp",
    )
    different_value_response = client.post(
        endpoint,
        json={
            "action": "cpu_epp",
            "value": "performance",
            "approval_grant_id": str(different_value_grant.grant_id),
        },
    )
    assert different_value_response.status_code == 403
    assert registry.get_grant(different_value_grant.grant_id).is_consumed is False

    replay_action = "hardware-replayed"
    replay = registry.issue_grant(
        tool_name="hardware_control",
        task_id=task_id,
        action_id=replay_action,
        fingerprint=generate_action_fingerprint(
            task_id,
            replay_action,
            "hardware_control",
            request_args,
        ),
        source=ApprovalSource.USER_CLI,
        target_path="hardware:cpu_epp",
    )
    replay_context = TrustedExecutionContext(
        task_id=task_id,
        action_id=replay_action,
        tool_name="hardware_control",
        action_fingerprint=replay.action_fingerprint,
        target_path=replay.target_path,
        approval_grant_id=replay.grant_id,
        registry=registry,
    )
    consumed, error = replay_context.verify_authorization("hardware_control", request_args)
    assert consumed is True and error is None

    replayed_response = client.post(
        endpoint,
        json={
            "action": "cpu_epp",
            "value": "performance",
            "approval_grant_id": str(replay.grant_id),
        },
    )
    assert replayed_response.status_code == 403
