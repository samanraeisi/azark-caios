"""
Phase 1 Daily Interactive MVP Regression Suite:
- Verifies all OperatorTaskState values map cleanly to the canonical 7-state lifecycle.
- Verifies RoadMapOperator.retry_task creates a linked new task for terminal states and blocks active retries.
- Verifies GET /api/v1/overview exposes truthful AirLLM queue telemetry, active tasks, recent errors,
  authoritative pending approvals (with arguments + expires_at), and zero hardcoded Ollama strings.
"""

from __future__ import annotations

# Credential-shaped values in this test module are DUMMY/TEST fixtures only.

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from api.v1.overview_router import router as overview_router
from core.operator.journal import OperatorTaskJournal
from core.operator.models import (
    CanonicalTaskLifecycle,
    OperatorTaskRecord,
    OperatorTaskState,
    ProposedTaskPlan,
    to_canonical_lifecycle,
)
from core.operator.orchestrator import RoadMapOperator
from core.security.execution_context import TrustedExecutionRegistry
from core.security.policy_gate import PendingApprovalStore, PolicyGate
from core.tools.base import BaseTool
from core.tools.registry import ToolRegistry
from core.tools.schemas import RiskLevel, ToolContract, ToolResult


def test_canonical_seven_state_task_lifecycle_mapping():
    mapped = {to_canonical_lifecycle(s) for s in OperatorTaskState}
    assert mapped == {
        CanonicalTaskLifecycle.QUEUED,
        CanonicalTaskLifecycle.PLANNING,
        CanonicalTaskLifecycle.RUNNING,
        CanonicalTaskLifecycle.WAITING_FOR_APPROVAL,
        CanonicalTaskLifecycle.COMPLETED,
        CanonicalTaskLifecycle.FAILED,
        CanonicalTaskLifecycle.CANCELLED,
    }

    rec = OperatorTaskRecord(instruction="Check workspace", state=OperatorTaskState.PAUSED_FOR_APPROVAL)
    summary = rec.to_summary_dict()
    assert summary["lifecycle_stage"] == "waiting_for_approval"
    assert summary["can_cancel"] is True
    assert summary["can_retry"] is False




class _StubReadTool(BaseTool):
    """Deterministic read-only stub tool for isolated operator observation testing."""

    def __init__(self, tool_name: str, payload: dict):
        # Assign attributes before BaseTool.__init__ reads self.name for logger setup
        self._tool_name = tool_name
        self._payload = payload
        super().__init__()

    @property
    def name(self) -> str:
        return self._tool_name

    @property
    def contract(self) -> ToolContract:
        return ToolContract(
            name=self._tool_name,
            description="Deterministic read-only stub tool for Phase 1 unit tests.",
            input_schema={"type": "object"},
            output_schema={"type": "object"},
            risk_level=RiskLevel.LOW,
            requires_human_approval=False,
        )

    def _run(self, **kwargs) -> ToolResult:
        return ToolResult(success=True, data=self._payload, evidence=self._payload)


@pytest.mark.asyncio
async def test_operator_safe_retry_links_new_task_and_blocks_active():
    journal = OperatorTaskJournal()

    async def fake_diagnosis(instruction, obs, understanding):
        return ProposedTaskPlan(summary="Diagnostic complete", proposed_steps=[])

    registry = ToolRegistry()
    registry.register(
        _StubReadTool(
            "git_status_inspect",
            {"branch": "feat/fedora-45-migration", "head_commit": "abc1234", "is_clean": True},
        )
    )
    registry.register(
        _StubReadTool(
            "workspace_list_files",
            {"entries": ["README.md", "backend", "frontend"]},
        )
    )

    op = RoadMapOperator(
        tool_registry=registry,
        policy_gate=PolicyGate(
            registry=TrustedExecutionRegistry(),
            store=PendingApprovalStore(),
        ),
        journal=journal,
        diagnosis_provider=fake_diagnosis,
    )

    # 1. Retrying an active (non-terminal) task must raise ValueError
    active_rec = OperatorTaskRecord(instruction="Active job", state=OperatorTaskState.DIAGNOSING)
    await journal.save(active_rec)
    with pytest.raises(ValueError):
        await op.retry_task(active_rec.task_id)

    # 2. Retrying a failed task creates a fresh linked task record
    failed_rec = OperatorTaskRecord(
        instruction="Inspect status",
        state=OperatorTaskState.FAILED,
        error_message="Simulated transient error",
    )
    await journal.save(failed_rec)

    retried = await op.retry_task(failed_rec.task_id)
    assert retried.task_id != failed_rec.task_id
    assert retried.retry_of_task_id == failed_rec.task_id
    assert retried.state == OperatorTaskState.COMPLETED
    assert retried.lifecycle_stage == "completed"


def test_overview_endpoint_delivers_truthful_airllm_queue_and_ten_second_snapshot(monkeypatch):
    monkeypatch.setenv("AZARK_API_KEY", "test-phase1-operator-key-2026")  # DUMMY/TEST fixture

    app = FastAPI()
    app.include_router(overview_router)

    now = datetime.now(timezone.utc)
    fake_approval = SimpleNamespace(
        request_id="req-123",
        task_id="op-task-1",
        session_id="sess-1",
        tool_name="sandbox_apply_patch",
        tool_arguments={"file_path": "README.md"},
        action_fingerprint="sha256:abc",
        requested_at=now,
        expires_at=now + timedelta(minutes=5),
    )

    active_task = OperatorTaskRecord(
        task_id="op-task-active",
        instruction="Verify tests",
        state=OperatorTaskState.PAUSED_FOR_APPROVAL,
    )
    failed_task = OperatorTaskRecord(
        task_id="op-task-fail",
        instruction="Broken run",
        state=OperatorTaskState.FAILED,
        error_message="AirLLM queue full",
    )

    fake_journal = SimpleNamespace(
        list_tasks=AsyncMock(return_value=[active_task, failed_task]),
    )
    fake_airllm = SimpleNamespace(
        health=AsyncMock(
            return_value={
                "provider": "airllm",
                "status": "healthy",
                "runtime_python_exists": True,
                "model_path_exists": True,
                "fast_model_path_exists": True,
                "warm_worker_active": True,
                "active_jobs": 1,
                "waiting_jobs": 2,
                "max_queue_size": 5,
                "idle_ttl_seconds": 300.0,
            }
        )
    )
    fake_nexus = SimpleNamespace(
        agent_registry=SimpleNamespace(_agents={}),
        tool_registry=SimpleNamespace(_tools={"git_status_inspect": object()}),
        approval_store=SimpleNamespace(get_all_pending=AsyncMock(return_value=[fake_approval])),
        operator_journal=fake_journal,
        airllm_provider=fake_airllm,
    )
    app.state.nexus = fake_nexus
    app.state.active_components = ["NexusGateway", "HermesCore", "AirLLMProvider"]

    client = TestClient(app)
    resp = client.get(
        "/api/v1/overview",
        headers={"X-AZARK-API-KEY": "test-phase1-operator-key-2026"},  # DUMMY/TEST fixture
    )
    assert resp.status_code == 200
    body = resp.json()

    assert "ollama" not in str(body["ai_core"]).lower()
    assert body["ai_core"]["queue"]["active_jobs"] == 1
    assert body["ai_core"]["queue"]["waiting_jobs"] == 2
    assert body["ai_core"]["queue"]["max_queue_size"] == 5
    assert body["ai_core"]["queue"]["warm_worker_active"] is True
    assert body["data_states"]["ai_core"] == "real"
    assert body["data_states"]["tasks"] == "real"
    assert body["data_states"]["approvals"] == "real"

    assert body["tasks"]["active_count"] == 1
    assert body["tasks"]["active"][0]["lifecycle_stage"] == "waiting_for_approval"
    assert body["tasks"]["recent_errors_count"] == 1
    assert body["approvals"]["pending_count"] == 1
    assert body["approvals"]["requests"][0]["tool_arguments"] == {"file_path": "README.md"}
    assert "expires_at" in body["approvals"]["requests"][0]
