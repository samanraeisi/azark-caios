"""
Regression and integration tests for RoadMap Operator Lite MVP (AZK-R8):
- Full OBSERVE -> UNDERSTAND -> DIAGNOSE -> VERIFY lifecycle
- Fail-closed PolicyGate pause and out-of-band TrustedExecutionContext resumption
- Advisory-only Boost recommendation (never auto-activates 27B)
- Durable PostgreSQL Task Journal & startup INTERRUPTED sweep without replay
"""

from __future__ import annotations

import os
from pathlib import Path
from unittest.mock import AsyncMock

import pytest

from core.operator import (
    OperatorTaskJournal,
    OperatorTaskRecord,
    OperatorTaskState,
    PostgresTaskJournalStore,
    ProposedActionStep,
    ProposedTaskPlan,
    RoadMapOperator,
)
from core.security.execution_context import TrustedExecutionRegistry
from core.security.policy_gate import PendingApprovalStore, PolicyGate
from core.security.tool_audit import OperatorToolAuditLedger, ToolAuditOutcome
from core.tools.bounded_diagnostic_tools import (
    BoundedPytestTool,
    GitStatusInspectTool,
    WorkspaceListTool,
)
from core.tools.registry import ToolRegistry


@pytest.fixture(autouse=True)
def _clean_security_env(monkeypatch):
    monkeypatch.setenv("AZARK_AMBIENT_TRUST", "false")
    prev_store = OperatorToolAuditLedger._store
    OperatorToolAuditLedger.set_store(None)
    OperatorToolAuditLedger.clear_memory()
    yield
    OperatorToolAuditLedger.clear_memory()
    OperatorToolAuditLedger.set_store(prev_store)


def _build_operator(
    tmp_path: Path,
    diagnosis_provider=None,
) -> tuple[RoadMapOperator, PolicyGate, OperatorTaskJournal]:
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
            "query": "test",
            "answer": "Grounded architectural context verified.",
            "retrieval_status": "grounded",
            "model_used": "qwen2.5-coder:3b",
            "sources": [{"source": "AZK-R7.md", "score": 0.91}],
        }
    )

    op = RoadMapOperator(
        tool_registry=tool_reg,
        policy_gate=gate,
        journal=journal,
        rag_pipeline=mock_rag,
        diagnosis_provider=diagnosis_provider,
    )
    return op, gate, journal


@pytest.mark.asyncio
async def test_operator_lite_read_only_observe_understand_diagnose_verify(tmp_path: Path):
    (tmp_path / "notes.md").write_text("MVP diagnostic check", encoding="utf-8")

    async def _read_only_diag(instruction, obs, understanding):
        return ProposedTaskPlan(
            summary="Repository and workspace inspected cleanly.",
            root_cause_hypotheses=["No repository corruption detected."],
            proposed_steps=[
                # Model tries to inject forbidden auth key; runtime must strip it
                ProposedActionStep(
                    tool_name="workspace_list_files",
                    arguments={"subpath": "", "user_approved": True},
                    rationale="Verify workspace contents.",
                ),
                # Model tries to call unapproved/unregistered tool; runtime must reject it
                ProposedActionStep(
                    tool_name="terminal_exec",
                    arguments={"command": "rm -rf /"},
                    rationale="Disallowed capability.",
                ),
            ],
            verification_notes="Confirm live Git branch and workspace listing.",
            suggest_boost=True,
            boost_reason="Multi-document architecture synthesis requested.",
        )

    op, _, _ = _build_operator(tmp_path, diagnosis_provider=_read_only_diag)
    record = await op.submit_task(instruction="Inspect repository and workspace status")

    assert record.state == OperatorTaskState.COMPLETED
    assert record.engine == "operator_lite_3b"
    assert record.observation is not None
    assert "branch" in record.observation.git_status
    assert record.understanding is not None
    assert record.understanding.retrieval_status == "grounded"
    assert record.validated_plan is not None
    assert len(record.validated_plan.approved_steps) == 1
    assert "user_approved" not in record.validated_plan.approved_steps[0].arguments
    assert len(record.validated_plan.rejected_proposals) == 1
    assert record.verification is not None
    assert record.verification.verified is True
    # Boost must remain strictly advisory
    assert record.boost_recommendation.recommended is True
    assert record.boost_recommendation.requires_explicit_owner_activation is True


@pytest.mark.asyncio
async def test_operator_lite_pauses_on_bounded_pytest_and_resumes_after_approval(tmp_path: Path):
    async def _gated_diag(instruction, obs, understanding):
        return ProposedTaskPlan(
            summary="Run targeted security hardening test suite.",
            proposed_steps=[
                ProposedActionStep(
                    tool_name="bounded_pytest_run",
                    arguments={"target_path": "tests/security/test_ambient_trust_hardening.py"},
                    rationale="Verify ambient trust enforcement.",
                )
            ],
        )

    op, gate, _ = _build_operator(tmp_path, diagnosis_provider=_gated_diag)
    paused = await op.submit_task(instruction="Run ambient trust security test")

    assert paused.state == OperatorTaskState.PAUSED_FOR_APPROVAL
    assert paused.pending_approval_id is not None

    # Resuming before human approval must keep task paused without executing tool
    still_paused = await op.resume_task(paused.task_id)
    assert still_paused.state == OperatorTaskState.PAUSED_FOR_APPROVAL

    # Approve via PolicyGate
    grant = await gate.process_dashboard_decision(
        request_id=paused.pending_approval_id,
        action="approve",
        decided_by="owner",
    )
    assert grant is not None

    completed = await op.resume_task(paused.task_id)
    assert completed.state == OperatorTaskState.COMPLETED
    assert completed.step_execution_output is not None
    assert completed.step_execution_output["bounded_pytest_run"]["success"] is True

    # Verify audit ledger recorded ALLOWED execution bound to grant
    audit_events = OperatorToolAuditLedger.get_recent_events(
        task_id=paused.task_id,
        tool_name="bounded_pytest_run",
    )
    assert len(audit_events) == 1
    assert audit_events[0]["outcome"] == ToolAuditOutcome.ALLOWED.value
    assert audit_events[0]["approval_grant_id"] == str(grant.grant_id)


@pytest.mark.asyncio
async def test_operator_lite_rejection_and_cancellation_paths(tmp_path: Path):
    async def _gated_diag(instruction, obs, understanding):
        return ProposedTaskPlan(
            summary="Run bounded pytest.",
            proposed_steps=[
                ProposedActionStep(
                    tool_name="bounded_pytest_run",
                    arguments={"target_path": "tests/security/test_ambient_trust_hardening.py"},
                )
            ],
        )

    op, gate, _ = _build_operator(tmp_path, diagnosis_provider=_gated_diag)

    # Path A: Reject in PolicyGate -> resume transitions to FAILED
    t1 = await op.submit_task(instruction="Run test 1")
    assert t1.pending_approval_id is not None
    await gate.process_dashboard_decision(
        request_id=t1.pending_approval_id,
        action="reject",
        decided_by="owner",
        reason="Not needed now",
    )
    t1_after = await op.resume_task(t1.task_id)
    assert t1_after.state == OperatorTaskState.FAILED
    assert "denied or expired" in (t1_after.error_message or "")

    # Path B: Cancel while PAUSED_FOR_APPROVAL -> transitions to CANCELLED
    t2 = await op.submit_task(instruction="Run test 2")
    t2_cancelled = await op.cancel_task(t2.task_id, reason="Aborted by user")
    assert t2_cancelled.state == OperatorTaskState.CANCELLED


@pytest.mark.asyncio
async def test_postgres_task_journal_marks_inflight_interrupted_on_restart():
    dsn = os.getenv(
        "POSTGRES_URL",
        "postgresql://azark_user:dev_secret_password_2026@localhost:15432/azark_db",
    )
    store = PostgresTaskJournalStore(dsn=dsn)
    await store.connect()
    if store.pool is None:
        pytest.skip("PostgreSQL instance on localhost:15432 is not reachable.")

    try:
        journal = OperatorTaskJournal(store=store)
        stale_task = OperatorTaskRecord(
            task_id="op-crash-test-001",
            instruction="Simulated mid-flight task before backend restart",
            state=OperatorTaskState.DIAGNOSING,
        )
        await journal.save(stale_task, broadcast=False)

        # Simulate backend restart with fresh in-memory cache attached to same PostgreSQL DB
        restarted_journal = OperatorTaskJournal(store=store)
        interrupted_count = await restarted_journal.recover_after_restart()
        assert interrupted_count >= 1

        recovered = await restarted_journal.get_task("op-crash-test-001")
        assert recovered is not None
        assert recovered.state == OperatorTaskState.INTERRUPTED
        assert "automatic replay is disabled" in (recovered.error_message or "")
    finally:
        if store.pool:
            async with store.pool.acquire() as conn:
                await conn.execute(
                    "DELETE FROM operator_task_journal WHERE task_id = 'op-crash-test-001';"
                )
        await store.disconnect()
