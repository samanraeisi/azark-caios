"""
API integration tests for Operator Boost (27B) Dashboard endpoints (AZK-R9):
- GET /api/v1/operator/boost/status
- POST /api/v1/operator/tasks/{task_id}/boost
"""

from __future__ import annotations
from tests.conftest import TEST_ADMIN_KEY, TEST_VIEWER_KEY

from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

from fastapi import FastAPI
from fastapi.testclient import TestClient

from api.v1.operator_router import router as operator_router
from core.operator import (
    BoostExecutionCoordinator,
    OperatorTaskJournal,
    ProposedTaskPlan,
    RoadMapOperator,
)
from core.resource_manager.governor import ResourceGovernor
from core.security.execution_context import TrustedExecutionRegistry
from core.security.policy_gate import PendingApprovalStore, PolicyGate
from core.tools.bounded_diagnostic_tools import GitStatusInspectTool, WorkspaceListTool
from core.tools.registry import ToolRegistry

ADMIN_HEADERS = {"X-AZARK-API-KEY": TEST_ADMIN_KEY}
VIEWER_HEADERS = {"X-AZARK-API-KEY": TEST_VIEWER_KEY}


def _build_boost_test_app(tmp_path: Path) -> FastAPI:
    app = FastAPI()
    sec_reg = TrustedExecutionRegistry()
    approval_store = PendingApprovalStore()
    gate = PolicyGate(registry=sec_reg, store=approval_store)
    journal = OperatorTaskJournal()
    tool_reg = ToolRegistry()
    tool_reg.register(GitStatusInspectTool())
    tool_reg.register(WorkspaceListTool(workspace_root=tmp_path))

    governor = ResourceGovernor(lock_file_path=str(tmp_path / "api_boost.lock"))

    async def _mock_boost(handoff):
        return {
            "analysis_summary": "27B deep architectural diagnosis complete.",
            "findings": ["Verified deterministic state transitions."],
            "supporting_evidence": ["git_status_inspect"],
            "uncertainties": [],
            "recommendations": ["Maintain fail-closed PolicyGate boundary."],
            "confidence_estimate": 0.91,
            "proposed_steps": [],
        }

    coordinator = BoostExecutionCoordinator(
        resource_governor=governor,
        boost_provider=_mock_boost,
        evict_vram_before_boost=False,
    )

    mock_rag = AsyncMock()
    mock_rag.answer_query = AsyncMock(
        return_value={
            "query": "q",
            "answer": "Grounded summary.",
            "retrieval_status": "grounded",
            "model_used": "qwen2.5-coder:3b",
            "sources": [],
        }
    )

    async def _lite_diag(instruction, obs, understanding):
        return ProposedTaskPlan(
            summary="Lite 3B triage complete.",
            suggest_boost=True,
            boost_reason="Requested deep analysis.",
        )

    operator = RoadMapOperator(
        tool_registry=tool_reg,
        policy_gate=gate,
        journal=journal,
        rag_pipeline=mock_rag,
        boost_coordinator=coordinator,
        diagnosis_provider=_lite_diag,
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
    return app


def test_boost_status_and_manual_escalation_endpoints(tmp_path: Path):
    app = _build_boost_test_app(tmp_path)
    client = TestClient(app)

    # 1. Status endpoint auth & payload check
    assert client.get("/api/v1/operator/boost/status").status_code == 401
    status_resp = client.get("/api/v1/operator/boost/status", headers=VIEWER_HEADERS)
    assert status_resp.status_code == 200
    assert status_resp.json()["boost"]["activation_policy"] == "manual_owner_only"

    # 2. Submit task via Lite
    create_resp = client.post(
        "/api/v1/operator/tasks",
        json={"instruction": "Deep architecture review"},
        headers=ADMIN_HEADERS,
    )
    assert create_resp.status_code == 200
    task_id = create_resp.json()["task"]["task_id"]
    assert create_resp.json()["task"]["boost_report"] is None

    # 3. Escalation endpoint enforces write RBAC (401 unauth, 403 viewer)
    assert client.post(f"/api/v1/operator/tasks/{task_id}/boost").status_code == 401
    assert (
        client.post(f"/api/v1/operator/tasks/{task_id}/boost", headers=VIEWER_HEADERS).status_code
        == 403
    )

    # 4. Admin escalates to Boost (27B) -> COMPLETED with boost_report attached
    boost_resp = client.post(
        f"/api/v1/operator/tasks/{task_id}/boost",
        headers=ADMIN_HEADERS,
    )
    assert boost_resp.status_code == 200
    boosted_task = boost_resp.json()["task"]
    assert boosted_task["engine"] == "operator_boost_27b"
    assert boosted_task["state"] == "COMPLETED"
    assert boosted_task["boost_report"]["analysis_summary"] == "27B deep architectural diagnosis complete."
