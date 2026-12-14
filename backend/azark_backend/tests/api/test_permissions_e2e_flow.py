from tests.conftest import TEST_EDGE_TOKEN, TEST_OPERATOR_KEY
from uuid import uuid4
import pytest
from fastapi.testclient import TestClient

from api.server import app
from core.agents.runtime_contract import (
    AgentExecutionMode,
    AgentPermissionRequest,
    AgentTask,
)
from core.security.execution_context import (
    TrustedExecutionContext,
    generate_action_fingerprint,
)
from core.tools.base import BaseTool
from core.tools.schemas import RiskLevel, ToolContract, ToolResult

AUTH_HEADERS = {"X-AZARK-API-KEY": TEST_OPERATOR_KEY}


class _CriticalE2EProbeTool(BaseTool):
    def __init__(self):
        self.calls = []
        super().__init__()

    @property
    def name(self) -> str:
        return "critical_e2e_probe"

    @property
    def contract(self) -> ToolContract:
        return ToolContract(
            name=self.name,
            description="Critical tool for full-stack E2E approval verification.",
            input_schema={"type": "object", "properties": {"command": {"type": "string"}}},
            output_schema={"type": "object"},
            risk_level=RiskLevel.CRITICAL,
            requires_human_approval=True,
        )

    def _run(self, **kwargs) -> ToolResult:
        self.calls.append(dict(kwargs))
        return ToolResult(
            success=True,
            data={"executed": True, "args": kwargs},
            evidence="e2e-probe-verified",
        )


def _recv_event(ws, expected_type: str, req_id: str, max_frames: int = 20):
    for _ in range(max_frames):
        frame = ws.receive_json()
        if frame.get("type") == expected_type and frame.get("data", {}).get("request_id") == req_id:
            return frame
    raise AssertionError(f"Did not receive {expected_type} for {req_id} within {max_frames} frames")


def test_e2e_approval_ws_decision_and_trusted_context_execution(monkeypatch):
    monkeypatch.setenv("AZARK_AMBIENT_TRUST", "false")
    probe = _CriticalE2EProbeTool()

    with TestClient(app) as client:
        nexus = app.state.nexus
        nexus.tool_registry.register(probe)
        try:
            blocked = nexus.tool_registry.execute_tool("critical_e2e_probe", command="echo hi")
            assert blocked.success is False
            assert "BLOCKED" in (blocked.error_message or "")

            task = AgentTask(
                trace_id=f"trace-{uuid4().hex[:8]}",
                instruction="Run E2E probe",
                workspace_dir="/workspace/AZARK",
                execution_mode=AgentExecutionMode.SANDBOX_WRITE,
            )
            req_id = f"req-{uuid4().hex[:8]}"
            args = {"command": "echo hi"}
            fp = generate_action_fingerprint(str(task.task_id), req_id, "critical_e2e_probe", args)
            perm_req = AgentPermissionRequest(
                session_id="sess-e2e-approve",
                transport_request_id=req_id,
                tool_name="critical_e2e_probe",
                tool_arguments=args,
                action_fingerprint=fp,
                metadata={"task_id": str(task.task_id)},
            )

            with client.websocket_connect(f"/ws/stream/test-perm-e2e?token={TEST_EDGE_TOKEN}") as ws:
                eval_fut = client.portal.start_task_soon(
                    nexus.permission_bridge.evaluate_request,
                    task,
                    "sess-e2e-approve",
                    perm_req,
                )

                req_evt = _recv_event(ws, "security.approval_required", req_id)
                assert req_evt["data"]["tool_name"] == "critical_e2e_probe"

                pending_res = client.get("/api/v1/security/permissions/pending", headers=AUTH_HEADERS)
                assert pending_res.status_code == 200
                assert any(r["request_id"] == req_id for r in pending_res.json()["pending_requests"])

                dec_res = client.post(
                    "/api/v1/security/permissions/decision",
                    headers=AUTH_HEADERS,
                    json={"request_id": req_id, "decision": "approve", "reason": "E2E approved"},
                )
                assert dec_res.status_code == 200
                dec_data = dec_res.json()
                assert dec_data["status"] == "APPROVED"

                app_evt = _recv_event(ws, "security.approval_approved", req_id)
                assert app_evt["data"]["grant_id"] == dec_data["grant_id"]

                approved, grant_id, outcome = eval_fut.result(timeout=5.0)
                assert approved is True
                assert str(grant_id) == dec_data["grant_id"]
                assert outcome == "allow_once"

            ctx = TrustedExecutionContext(
                task_id=str(task.task_id),
                action_id=req_id,
                tool_name="critical_e2e_probe",
                action_fingerprint=fp,
                approval_grant_id=grant_id,
                registry=nexus.security_registry,
            )
            exec_res = nexus.tool_registry.execute_tool(
                "critical_e2e_probe",
                execution_context=ctx,
                command="echo hi",
            )
            assert exec_res.success is True
            assert exec_res.evidence == "e2e-probe-verified"
            assert len(probe.calls) == 1

            replay_res = nexus.tool_registry.execute_tool(
                "critical_e2e_probe",
                execution_context=ctx,
                command="echo hi",
            )
            assert replay_res.success is False
            assert len(probe.calls) == 1
        finally:
            nexus.tool_registry._tools.pop("critical_e2e_probe", None)


def test_e2e_rejection_ws_decision_blocks_execution(monkeypatch):
    monkeypatch.setenv("AZARK_AMBIENT_TRUST", "false")
    probe = _CriticalE2EProbeTool()

    with TestClient(app) as client:
        nexus = app.state.nexus
        nexus.tool_registry.register(probe)
        try:
            task = AgentTask(
                trace_id=f"trace-{uuid4().hex[:8]}",
                instruction="Run rejected E2E probe",
                workspace_dir="/workspace/AZARK",
                execution_mode=AgentExecutionMode.SANDBOX_WRITE,
            )
            req_id = f"req-{uuid4().hex[:8]}"
            args = {"command": "rm -rf /tmp/test"}
            fp = generate_action_fingerprint(str(task.task_id), req_id, "critical_e2e_probe", args)
            perm_req = AgentPermissionRequest(
                session_id="sess-e2e-reject",
                transport_request_id=req_id,
                tool_name="critical_e2e_probe",
                tool_arguments=args,
                action_fingerprint=fp,
                metadata={"task_id": str(task.task_id)},
            )

            with client.websocket_connect(f"/ws/stream/test-perm-e2e?token={TEST_EDGE_TOKEN}") as ws:
                eval_fut = client.portal.start_task_soon(
                    nexus.permission_bridge.evaluate_request,
                    task,
                    "sess-e2e-reject",
                    perm_req,
                )

                _recv_event(ws, "security.approval_required", req_id)

                dec_res = client.post(
                    "/api/v1/security/permissions/decision",
                    headers=AUTH_HEADERS,
                    json={"request_id": req_id, "decision": "reject", "reason": "E2E denied"},
                )
                assert dec_res.status_code == 200
                assert dec_res.json()["status"] == "REJECTED"

                _recv_event(ws, "security.approval_rejected", req_id)

                approved, grant_id, outcome = eval_fut.result(timeout=5.0)
                assert approved is False
                assert grant_id is None
                assert outcome == "deny"
                assert len(probe.calls) == 0
        finally:
            nexus.tool_registry._tools.pop("critical_e2e_probe", None)
