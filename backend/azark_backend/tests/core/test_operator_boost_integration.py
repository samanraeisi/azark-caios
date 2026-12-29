"""
Security and resource-governance tests for Operator Boost (Qwen3.8-27B) integration (AZK-R9):
- Verifies Operator Lite never auto-activates Boost even when recommended
- Verifies explicit escalate_to_boost acquires and releases exclusive GPU flock lease
- Verifies Boost proposals still pass through _validate_plan() and PolicyGate approval
- Verifies fail-closed rejection when GPU lease is already locked
"""

from __future__ import annotations

import fcntl
import os
from pathlib import Path
from unittest.mock import AsyncMock

import pytest

from core.operator import (
    BoostExecutionCoordinator,
    OperatorTaskJournal,
    OperatorTaskState,
    ProposedTaskPlan,
    RoadMapOperator,
)
from core.resource_manager.governor import ResourceGovernor
from core.security.execution_context import TrustedExecutionRegistry
from core.security.policy_gate import PendingApprovalStore, PolicyGate
from core.security.tool_audit import OperatorToolAuditLedger
from core.tools.bounded_diagnostic_tools import (
    BoundedPytestTool,
    GitStatusInspectTool,
    WorkspaceListTool,
)
from core.tools.registry import ToolRegistry


@pytest.fixture(autouse=True)
def _isolate_security_env(monkeypatch):
    monkeypatch.setenv("AZARK_AMBIENT_TRUST", "false")
    prev_store = OperatorToolAuditLedger._store
    OperatorToolAuditLedger.set_store(None)
    OperatorToolAuditLedger.clear_memory()
    yield
    OperatorToolAuditLedger.clear_memory()
    OperatorToolAuditLedger.set_store(prev_store)


@pytest.mark.asyncio
async def test_boost_never_auto_runs_and_enforces_gpu_lease_and_policy_gate(tmp_path: Path):
    lock_path = tmp_path / "azark_r9_gpu.lock"
    governor = ResourceGovernor(lock_file_path=str(lock_path))
    lease_observed_locked = False
    captured_handoff = None

    async def _mock_boost_provider(handoff):
        nonlocal lease_observed_locked, captured_handoff
        captured_handoff = handoff
        lease_observed_locked = governor.is_gpu_lease_active()
        return {
            "analysis_summary": "Deep 27B synthesis confirmed security boundary integrity.",
            "findings": ["All bounded diagnostic tools enforce fail-closed contracts."],
            "supporting_evidence": ["git_status_inspect", "AZK-R7.md"],
            "uncertainties": [],
            "recommendations": ["Run bounded_pytest_run on ambient trust hardening suite."],
            "confidence_estimate": 0.94,
            "proposed_steps": [
                # Forbidden capability must be dropped by _validate_plan
                {
                    "tool_name": "terminal_exec",
                    "arguments": {"command": "whoami"},
                    "rationale": "Disallowed shell execution.",
                },
                # Allowed MEDIUM-risk capability must still pause at PolicyGate
                {
                    "tool_name": "bounded_pytest_run",
                    "arguments": {
                        "target_path": "tests/security/test_ambient_trust_hardening.py",
                        "user_approved": True,
                    },
                    "rationale": "Verify security invariants.",
                },
            ],
        }

    coordinator = BoostExecutionCoordinator(
        resource_governor=governor,
        boost_provider=_mock_boost_provider,
        evict_vram_before_boost=False,
    )

    async def _lite_diag(instruction, obs, understanding):
        return ProposedTaskPlan(
            summary="Initial 3B triage complete; deep architectural check recommended.",
            root_cause_hypotheses=["Requires cross-layer verification."],
            proposed_steps=[],
            suggest_boost=True,
            boost_reason="Complex cross-layer security audit.",
        )

    sec_reg = TrustedExecutionRegistry()
    approval_store = PendingApprovalStore()
    gate = PolicyGate(registry=sec_reg, store=approval_store)
    journal = OperatorTaskJournal()
    tool_reg = ToolRegistry()
    tool_reg.register(GitStatusInspectTool())
    tool_reg.register(WorkspaceListTool(workspace_root=tmp_path))
    tool_reg.register(BoundedPytestTool())

    mock_rag = AsyncMock()
    mock_rag.answer_query = AsyncMock(
        return_value={
            "query": "audit",
            "answer": "Grounded R7/R8 architecture notes.",
            "retrieval_status": "grounded",
            "model_used": "qwen2.5-coder:3b",
            "sources": [{"source": "AZK-R7.md", "score": 0.92}],
        }
    )

    operator = RoadMapOperator(
        tool_registry=tool_reg,
        policy_gate=gate,
        journal=journal,
        rag_pipeline=mock_rag,
        boost_coordinator=coordinator,
        diagnosis_provider=_lite_diag,
    )

    # 1. Submit task -> Lite recommends Boost, MUST NOT auto-execute 27B
    task = await operator.submit_task(instruction="Perform deep architecture security audit")
    assert task.state == OperatorTaskState.COMPLETED
    assert task.engine == "operator_lite_3b"
    assert task.boost_recommendation.recommended is True
    assert task.boost_report is None
    assert governor.is_gpu_lease_active() is False

    # 2. Explicitly escalate to Operator Boost (27B)
    escalated = await operator.escalate_to_boost(task.task_id)
    assert lease_observed_locked is True
    assert governor.is_gpu_lease_active() is False  # Released cleanly in finally
    assert captured_handoff is not None
    assert captured_handoff.operator_task_id == task.task_id
    assert escalated.engine == "operator_boost_27b"
    assert escalated.boost_report is not None
    assert escalated.boost_report.confidence_estimate == pytest.approx(0.94)

    # 3. Verify 27B output was sanitized and paused at PolicyGate (never bypassed!)
    assert escalated.state == OperatorTaskState.PAUSED_FOR_APPROVAL
    assert escalated.pending_approval_id is not None
    assert escalated.pending_step is not None
    assert escalated.pending_step.tool_name == "bounded_pytest_run"
    assert "user_approved" not in escalated.pending_step.arguments
    assert len(escalated.validated_plan.rejected_proposals) == 1

    # 4. Approve in PolicyGate and resume -> COMPLETED
    grant = await gate.process_dashboard_decision(
        request_id=escalated.pending_approval_id,
        action="approve",
        decided_by="owner",
    )
    assert grant is not None
    final_task = await operator.resume_task(task.task_id)
    assert final_task.state == OperatorTaskState.COMPLETED
    assert "Operator Boost (27B) Analysis:" in (final_task.final_response or "")


@pytest.mark.asyncio
async def test_boost_fails_closed_when_gpu_lease_already_held(tmp_path: Path):
    lock_path = tmp_path / "busy_gpu.lock"
    governor = ResourceGovernor(lock_file_path=str(lock_path))

    # Simulate another process actively holding the GPU flock
    fd = os.open(str(lock_path), os.O_CREAT | os.O_RDWR, 0o666)
    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    try:
        coordinator = BoostExecutionCoordinator(
            resource_governor=governor,
            boost_provider=AsyncMock(),
            evict_vram_before_boost=False,
        )
        sec_reg = TrustedExecutionRegistry()
        gate = PolicyGate(registry=sec_reg, store=PendingApprovalStore())
        journal = OperatorTaskJournal()
        tool_reg = ToolRegistry()
        tool_reg.register(GitStatusInspectTool())
        tool_reg.register(WorkspaceListTool(workspace_root=tmp_path))

        mock_rag = AsyncMock()
        mock_rag.answer_query = AsyncMock(
            return_value={
                "query": "q",
                "answer": "ok",
                "retrieval_status": "none",
                "model_used": "qwen2.5-coder:3b",
                "sources": [],
            }
        )

        operator = RoadMapOperator(
            tool_registry=tool_reg,
            policy_gate=gate,
            journal=journal,
            rag_pipeline=mock_rag,
            boost_coordinator=coordinator,
        )
        task = await operator.submit_task(instruction="Inspect repository")
        failed = await operator.escalate_to_boost(task.task_id)
        assert failed.state == OperatorTaskState.FAILED
        assert "GPU lease is currently held" in (failed.error_message or "")
    finally:
        fcntl.flock(fd, fcntl.LOCK_UN)
        os.close(fd)


@pytest.mark.asyncio
async def test_concurrent_boost_same_task_rejected_without_clobbering_state(tmp_path: Path):
    import asyncio

    lock_path = tmp_path / "inflight_boost.lock"
    governor = ResourceGovernor(lock_file_path=str(lock_path))
    started = asyncio.Event()
    release = asyncio.Event()

    async def _slow_boost(_handoff):
        started.set()
        await release.wait()
        return {
            "analysis_summary": "Slow 27B run finished cleanly.",
            "findings": [],
            "supporting_evidence": [],
            "uncertainties": [],
            "recommendations": [],
            "confidence_estimate": 0.9,
            "proposed_steps": [],
        }

    coordinator = BoostExecutionCoordinator(
        resource_governor=governor,
        boost_provider=_slow_boost,
        evict_vram_before_boost=False,
    )
    sec_reg = TrustedExecutionRegistry()
    gate = PolicyGate(registry=sec_reg, store=PendingApprovalStore())
    journal = OperatorTaskJournal()
    tool_reg = ToolRegistry()
    tool_reg.register(GitStatusInspectTool())
    tool_reg.register(WorkspaceListTool(workspace_root=tmp_path))

    mock_rag = AsyncMock()
    mock_rag.answer_query = AsyncMock(
        return_value={
            "query": "q",
            "answer": "ok",
            "retrieval_status": "none",
            "model_used": "qwen2.5-coder:3b",
            "sources": [],
        }
    )

    operator = RoadMapOperator(
        tool_registry=tool_reg,
        policy_gate=gate,
        journal=journal,
        rag_pipeline=mock_rag,
        boost_coordinator=coordinator,
    )
    task = await operator.submit_task(instruction="Inspect repository")

    first = asyncio.create_task(operator.escalate_to_boost(task.task_id))
    await started.wait()

    # Duplicate retry (e.g., after BFF timeout) must fail closed with ValueError (HTTP 409)
    # without clobbering the active task's state to FAILED.
    with pytest.raises(ValueError, match="already running"):
        await operator.escalate_to_boost(task.task_id)

    current = await journal.get_task(task.task_id)
    assert current is not None
    assert current.state == OperatorTaskState.DIAGNOSING

    release.set()
    completed = await first
    assert completed.state == OperatorTaskState.COMPLETED
    assert completed.boost_report is not None
    assert completed.boost_report.analysis_summary == "Slow 27B run finished cleanly."
    assert governor.is_gpu_lease_active() is False
    # After completion, task_id is released from the in-flight guard.
    assert task.task_id not in operator._in_flight_boost_tasks
