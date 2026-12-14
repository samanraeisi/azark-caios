"""
End-to-end RoadMapOperator workflow tests for R10 Sandbox Patching:
- Model proposes dry-run diff (LOW) + sandbox_apply_patch (HIGH)
- Operator runs dry-run diff automatically, then pauses at PolicyGate (PAUSED_FOR_APPROVAL)
- Owner approves in PolicyGate -> Operator resumes and atomically applies patch in sandbox
"""

from __future__ import annotations

from pathlib import Path
from unittest.mock import AsyncMock

import pytest

from core.operator import (
    OperatorTaskJournal,
    OperatorTaskState,
    ProposedActionStep,
    ProposedTaskPlan,
    RoadMapOperator,
)
from core.security.execution_context import TrustedExecutionRegistry
from core.security.policy_gate import PendingApprovalStore, PolicyGate
from core.security.tool_audit import OperatorToolAuditLedger
from core.tools.bounded_diagnostic_tools import GitStatusInspectTool, WorkspaceListTool
from core.tools.registry import ToolRegistry
from core.tools.sandbox_patch_tools import (
    SandboxApplyPatchTool,
    SandboxProposePatchTool,
    SandboxReadFileTool,
    _compute_unified_diff,
)


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch):
    monkeypatch.setenv("AZARK_AMBIENT_TRUST", "false")
    prev_store = OperatorToolAuditLedger._store
    OperatorToolAuditLedger.set_store(None)
    OperatorToolAuditLedger.clear_memory()
    yield
    OperatorToolAuditLedger.clear_memory()
    OperatorToolAuditLedger.set_store(prev_store)


@pytest.mark.asyncio
async def test_operator_end_to_end_propose_patch_pause_approve_and_apply(tmp_path: Path):
    ws = tmp_path / "sandbox_ws"
    ws.mkdir()
    target = ws / "execution_guard.py"
    original = "MAX_LEVERAGE = 50\n"
    updated = "MAX_LEVERAGE = 10\n"
    target.write_text(original, encoding="utf-8")

    _, expected_sha, _, _ = _compute_unified_diff("execution_guard.py", original, updated)

    sec_reg = TrustedExecutionRegistry()
    approval_store = PendingApprovalStore()
    gate = PolicyGate(registry=sec_reg, store=approval_store)
    journal = OperatorTaskJournal()

    tool_reg = ToolRegistry()
    tool_reg.register(GitStatusInspectTool())
    tool_reg.register(WorkspaceListTool(workspace_root=ws))
    tool_reg.register(SandboxReadFileTool(workspace_root=ws))
    tool_reg.register(SandboxProposePatchTool(workspace_root=ws))
    tool_reg.register(SandboxApplyPatchTool(workspace_root=ws))

    mock_rag = AsyncMock()
    mock_rag.answer_query = AsyncMock(
        return_value={
            "query": "leverage",
            "answer": "Risk guardrail policy caps leverage at 10x.",
            "retrieval_status": "grounded",
            "model_used": "qwen2.5-coder:3b",
            "sources": [{"source": "RISK_POLICY.md", "score": 0.95}],
        }
    )

    async def _patch_diag(instruction, obs, understanding):
        return ProposedTaskPlan(
            summary="Reduce MAX_LEVERAGE from 50 to 10 in sandbox execution_guard.py.",
            root_cause_hypotheses=["MAX_LEVERAGE=50 violates risk guardrail cap."],
            proposed_steps=[
                ProposedActionStep(
                    tool_name="sandbox_propose_patch",
                    arguments={
                        "file_path": "execution_guard.py",
                        "expected_original": "MAX_LEVERAGE = 50",
                        "replacement_content": "MAX_LEVERAGE = 10",
                    },
                    rationale="Generate dry-run unified diff for owner inspection.",
                ),
                ProposedActionStep(
                    tool_name="sandbox_apply_patch",
                    arguments={
                        "file_path": "execution_guard.py",
                        "expected_original": "MAX_LEVERAGE = 50",
                        "replacement_content": "MAX_LEVERAGE = 10",
                        "expected_patch_sha256": expected_sha,
                    },
                    rationale="Apply approved leverage cap patch inside sandbox.",
                ),
            ],
        )

    operator = RoadMapOperator(
        tool_registry=tool_reg,
        policy_gate=gate,
        journal=journal,
        rag_pipeline=mock_rag,
        diagnosis_provider=_patch_diag,
    )

    # 1. Submit task -> LOW step runs (diff generated), HIGH step pauses at PolicyGate
    paused_task = await operator.submit_task(instruction="Cap MAX_LEVERAGE to 10 in sandbox")
    assert paused_task.state == OperatorTaskState.PAUSED_FOR_APPROVAL
    assert paused_task.pending_approval_id is not None
    assert paused_task.step_execution_output is not None
    assert "sandbox_propose_patch" in paused_task.step_execution_output
    assert paused_task.step_execution_output["sandbox_propose_patch"]["success"] is True
    # File must still contain original value until approved
    assert target.read_text(encoding="utf-8") == original

    # 2. Owner approves in PolicyGate
    grant = await gate.process_dashboard_decision(
        request_id=paused_task.pending_approval_id,
        action="approve",
        decided_by="owner",
        reason="Verified unified diff",
    )
    assert grant is not None

    # 3. Resume task -> applies patch atomically and completes verification
    completed_task = await operator.resume_task(paused_task.task_id)
    assert completed_task.state == OperatorTaskState.COMPLETED
    assert completed_task.verification is not None
    assert completed_task.verification.verified is True
    assert completed_task.step_execution_output["sandbox_apply_patch"]["success"] is True
    assert target.read_text(encoding="utf-8") == updated
