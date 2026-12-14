"""
API integration tests for RoadMap Operator Lite MVP endpoints (AZK-R8):
- Authentication & RBAC boundaries (Admin/Operator vs Viewer vs Unauthenticated)
- End-to-end REST workflow: POST /operator/tasks -> PAUSED_FOR_APPROVAL
  -> POST /security/permissions/decision -> POST /operator/tasks/{id}/resume -> COMPLETED
"""

from __future__ import annotations
from tests.conftest import TEST_ADMIN_KEY, TEST_VIEWER_KEY

from types import SimpleNamespace
from unittest.mock import AsyncMock

from fastapi import FastAPI
from fastapi.testclient import TestClient

from api.v1.operator_router import router as operator_router
from api.v1.permissions_router import router as permissions_router
from core.operator import (
    OperatorTaskJournal,
    ProposedActionStep,
    ProposedTaskPlan,
    RoadMapOperator,
)
from core.security.execution_context import TrustedExecutionRegistry
from core.security.policy_gate import PendingApprovalStore, PolicyGate
from core.security.tool_audit import OperatorToolAuditLedger
from core.tools.bounded_diagnostic_tools import (
    BoundedPytestTool,
    GitStatusInspectTool,
    WorkspaceListTool,
)
from core.tools.registry import ToolRegistry

ADMIN_HEADERS = {"X-AZARK-API-KEY": TEST_ADMIN_KEY}
VIEWER_HEADERS = {"X-AZARK-API-KEY": TEST_VIEWER_KEY}


def _create_test_app() -> FastAPI:
    app = FastAPI()
    sec_reg = TrustedExecutionRegistry()
    approval_store = PendingApprovalStore()
    gate = PolicyGate(registry=sec_reg, store=approval_store)
    journal = OperatorTaskJournal()

    tool_reg = ToolRegistry()
    tool_reg.register(GitStatusInspectTool())
    tool_reg.register(WorkspaceListTool())
    tool_reg.register(BoundedPytestTool())

    mock_rag = AsyncMock()
    mock_rag.answer_query = AsyncMock(
        return_value={
            "query": "test",
            "answer": "Grounded local summary.",
            "retrieval_status": "grounded",
            "model_used": "qwen2.5-coder:3b",
            "sources": [],
        }
    )

    async def _diag_provider(instruction, obs, understanding):
        if "pytest" in instruction.lower():
            return ProposedTaskPlan(
                summary="Diagnosed need for security suite execution.",
                proposed_steps=[
                    ProposedActionStep(
                        tool_name="bounded_pytest_run",
                        arguments={"target_path": "tests/security/test_ambient_trust_hardening.py"},
                        rationale="Run targeted security check.",
                    )
                ],
            )
        return ProposedTaskPlan(
            summary="Read-only inspection complete.",
            proposed_steps=[],
        )

    operator = RoadMapOperator(
        tool_registry=tool_reg,
        policy_gate=gate,
        journal=journal,
        rag_pipeline=mock_rag,
        diagnosis_provider=_diag_provider,
    )

    app.state.nexus = SimpleNamespace(
        security_registry=sec_reg,
        approval_store=approval_store,
        policy_gate=gate,
        tool_registry=tool_reg,
        operator_journal=journal,
        operator=operator,
    )
    app.include_router(operator_router)
    app.include_router(permissions_router)
    return app


def test_operator_api_auth_and_end_to_end_approval_resume_flow(monkeypatch):
    monkeypatch.setenv("AZARK_AMBIENT_TRUST", "false")
    monkeypatch.setenv("AZARK_VIEWER_KEY", TEST_VIEWER_KEY)
    monkeypatch.setenv("AZARK_ADMIN_KEY", TEST_ADMIN_KEY)
    prev_store = OperatorToolAuditLedger._store
    OperatorToolAuditLedger.set_store(None)
    OperatorToolAuditLedger.clear_memory()

    try:
        app = _create_test_app()
        client = TestClient(app)

        # 1. Auth checks
        unauth = client.post("/api/v1/operator/tasks", json={"instruction": "Check git status"})
        assert unauth.status_code == 401

        viewer = client.post(
            "/api/v1/operator/tasks",
            json={"instruction": "Check git status"},
            headers=VIEWER_HEADERS,
        )
        assert viewer.status_code == 403

        # 2. Submit gated diagnostic task -> PAUSED_FOR_APPROVAL
        create_resp = client.post(
            "/api/v1/operator/tasks",
            json={"instruction": "Run pytest security verification"},
            headers=ADMIN_HEADERS,
        )
        assert create_resp.status_code == 200
        task_data = create_resp.json()["task"]
        task_id = task_data["task_id"]
        approval_id = task_data["pending_approval_id"]
        assert task_data["state"] == "PAUSED_FOR_APPROVAL"
        assert approval_id is not None

        # 3. Approve via authoritative permissions endpoint
        decision_resp = client.post(
            "/api/v1/security/permissions/decision",
            json={
                "request_id": approval_id,
                "decision": "approve",
                "reason": "Approved diagnostic run in R8 test",
            },
            headers=ADMIN_HEADERS,
        )
        assert decision_resp.status_code == 200

        # 4. Resume Operator task -> COMPLETED
        resume_resp = client.post(
            f"/api/v1/operator/tasks/{task_id}/resume",
            headers=ADMIN_HEADERS,
        )
        assert resume_resp.status_code == 200
        resumed_task = resume_resp.json()["task"]
        assert resumed_task["state"] == "COMPLETED"
        assert resumed_task["verification"]["verified"] is True

        # 5. Verify list and detail GET endpoints work for Viewer role as well
        list_resp = client.get("/api/v1/operator/tasks", headers=VIEWER_HEADERS)
        assert list_resp.status_code == 200
        assert list_resp.json()["count"] >= 1

        detail_resp = client.get(f"/api/v1/operator/tasks/{task_id}", headers=VIEWER_HEADERS)
        assert detail_resp.status_code == 200
        assert detail_resp.json()["task"]["task_id"] == task_id
    finally:
        OperatorToolAuditLedger.clear_memory()
        OperatorToolAuditLedger.set_store(prev_store)
