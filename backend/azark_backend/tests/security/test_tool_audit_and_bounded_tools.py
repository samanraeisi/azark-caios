"""
Regression and security verification suite for AZK-R7:
- OperatorToolAuditLedger immutability, sanitization, and PolicyGate integration
- Bounded diagnostic capabilities (GitStatusInspectTool, BoundedPytestTool, WorkspaceListTool)
- PostgreSQL append-only trigger enforcement
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

import asyncpg
import pytest

from core.security.execution_context import (
    ApprovalSource,
    TrustedExecutionRegistry,
    generate_action_fingerprint,
)
from core.security.policy_gate import PolicyGate, PendingApprovalStore
from core.security.tool_audit import (
    OperatorToolAuditLedger,
    PostgresToolAuditStore,
    ToolAuditOutcome,
)
from core.security.tool_audit.models import ToolExecutionAuditEvent
from core.tools.base import BaseTool
from core.tools.bounded_diagnostic_tools import (
    BoundedPytestTool,
    GitStatusInspectTool,
    WorkspaceListTool,
)
from core.tools.registry import ToolRegistry
from core.tools.schemas import RiskLevel, ToolContract, ToolResult


class _DummySensitiveTool(BaseTool):
    @property
    def name(self) -> str:
        return "dummy_sensitive_tool"

    @property
    def contract(self) -> ToolContract:
        return ToolContract(
            name=self.name,
            description="Test tool verifying audit sanitization and policy enforcement.",
            input_schema={"type": "object"},
            output_schema={"type": "object"},
            risk_level=RiskLevel.MEDIUM,
            requires_human_approval=True,
        )

    def _run(self, **kwargs: Any) -> ToolResult:
        return ToolResult(success=True, data={"ok": True}, evidence="dummy_executed")


@pytest.fixture(autouse=True)
def _isolated_ledger(monkeypatch):
    monkeypatch.setenv("AZARK_AMBIENT_TRUST", "false")
    prev_store = OperatorToolAuditLedger._store
    OperatorToolAuditLedger.set_store(None)
    OperatorToolAuditLedger.clear_memory()
    yield
    OperatorToolAuditLedger.clear_memory()
    OperatorToolAuditLedger.set_store(prev_store)


def test_audit_ledger_records_blocked_injection_and_masks_secrets():
    registry = ToolRegistry()
    registry.register(_DummySensitiveTool())

    res = registry.execute_tool(
        "dummy_sensitive_tool",
        api_key="super-secret-key-999",
        user_approved=True,
        query="safe_query",
    )
    assert res.success is False
    assert res.evidence == "POLICY_GATE_BLOCKED"

    events = OperatorToolAuditLedger.get_recent_events(limit=5)
    assert len(events) == 1
    evt = events[0]
    assert evt["tool_name"] == "dummy_sensitive_tool"
    assert evt["outcome"] == ToolAuditOutcome.BLOCKED_INJECTION.value
    assert evt["sanitized_args"]["api_key"] == "***REDACTED***"
    assert evt["sanitized_args"]["user_approved"] == "***REDACTED_RESERVED***"
    assert evt["sanitized_args"]["query"] == "safe_query"


@pytest.mark.asyncio
async def test_end_to_end_policy_approval_to_bounded_pytest_audit():
    from core.agents.runtime_contract import AgentPermissionRequest
    from core.security.execution_context import TrustedExecutionContext

    sec_registry = TrustedExecutionRegistry()
    approval_store = PendingApprovalStore()
    gate = PolicyGate(registry=sec_registry, store=approval_store)
    tool_registry = ToolRegistry()
    tool_registry.register(BoundedPytestTool())

    req_id = "req-r7-01"
    task_id = "task-r7-e2e"
    target_args = {"target_path": "tests/security/test_ambient_trust_hardening.py"}

    # 1. Execution without context must be blocked and audited as BLOCKED_POLICY
    blocked_res = tool_registry.execute_tool("bounded_pytest_run", **target_args)
    assert blocked_res.success is False

    # 2. Register permission request in store and approve via PolicyGate dashboard decision
    perm_req = AgentPermissionRequest(
        session_id="sess-r7-01",
        transport_request_id=req_id,
        tool_name="bounded_pytest_run",
        tool_title="Run ambient trust hardening tests",
        tool_kind="diagnostic_test",
        tool_arguments=target_args,
        metadata={"task_id": task_id},
    )
    await approval_store.add_request(perm_req, task_id=task_id)
    grant = await gate.process_dashboard_decision(
        request_id=req_id,
        action="approve",
        decided_by="owner",
    )
    assert grant is not None

    ctx = TrustedExecutionContext(
        task_id=task_id,
        action_id=req_id,
        tool_name="bounded_pytest_run",
        action_fingerprint=grant.action_fingerprint,
        approval_grant_id=grant.grant_id,
        registry=sec_registry,
    )

    # 3. Execute with valid TrustedExecutionContext
    allowed_res = tool_registry.execute_tool(
        "bounded_pytest_run",
        execution_context=ctx,
        **target_args,
    )
    assert allowed_res.success is True
    assert allowed_res.data["exit_code"] == 0

    events = OperatorToolAuditLedger.get_recent_events(limit=10)
    assert len(events) == 2
    assert events[0]["outcome"] == ToolAuditOutcome.ALLOWED.value
    assert events[0]["task_id"] == task_id
    assert events[0]["action_id"] == req_id
    assert events[0]["approval_grant_id"] == str(grant.grant_id)
    assert events[0]["action_fingerprint"] == generate_action_fingerprint(
        task_id, req_id, "bounded_pytest_run", target_args
    )
    assert events[1]["outcome"] == ToolAuditOutcome.BLOCKED_POLICY.value


@pytest.mark.parametrize(
    "malicious_target",
    [
        "-c /etc/passwd",
        "--rootdir=/tmp",
        "../core/security/ambient_trust.py",
        "tests/../../etc/passwd",
        "/etc/hosts",
        "core/tools/base.py",
        "tests/non_existent_suite_xyz.py",
    ],
)
def test_bounded_pytest_blocks_flag_injection_and_path_escapes(malicious_target: str):
    sec_registry = TrustedExecutionRegistry()
    tool = BoundedPytestTool()
    args = {"target_path": malicious_target}
    fp = generate_action_fingerprint("task-sec", "act-sec", tool.name, args)
    grant = sec_registry.issue_grant(
        tool_name=tool.name,
        task_id="task-sec",
        action_id="act-sec",
        fingerprint=fp,
        source=ApprovalSource.USER_CLI,
    )
    from core.security.execution_context import TrustedExecutionContext

    ctx = TrustedExecutionContext(
        task_id="task-sec",
        action_id="act-sec",
        tool_name=tool.name,
        action_fingerprint=fp,
        approval_grant_id=grant.grant_id,
        registry=sec_registry,
    )

    res = tool.execute(execution_context=ctx, **args)
    assert res.success is False
    assert res.evidence == "BOUNDARY_VIOLATION"


def test_git_status_inspect_and_workspace_list_tools(tmp_path: Path):
    git_tool = GitStatusInspectTool()
    git_res = git_tool.execute()
    assert git_res.success is True
    assert "branch" in git_res.data
    assert "head_commit" in git_res.data
    assert isinstance(git_res.data["status_lines"], list)

    # Extra arguments must be rejected
    bad_git = git_tool.execute(arbitrary_flag="--exec=whoami")
    assert bad_git.success is False
    assert bad_git.evidence == "ARGUMENT_BOUNDARY_VIOLATION"

    # Workspace list tool isolation check
    (tmp_path / "sample.txt").write_text("hello", encoding="utf-8")
    ws_tool = WorkspaceListTool(workspace_root=tmp_path)
    ok_list = ws_tool.execute()
    assert ok_list.success is True
    assert ok_list.data["entries"][0]["name"] == "sample.txt"

    escape_list = ws_tool.execute(subpath="../../")
    assert escape_list.success is False
    assert escape_list.evidence == "PATH_TRAVERSAL_DENIED"


@pytest.mark.asyncio
async def test_postgres_tool_audit_store_immutability_trigger():
    dsn = os.getenv(
        "POSTGRES_URL",
        "postgresql://azark_user:dev_secret_password_2026@localhost:15432/azark_db",
    )
    store = PostgresToolAuditStore(dsn=dsn)
    await store.connect()
    if store.pool is None:
        pytest.skip("PostgreSQL instance on localhost:15432 is not reachable.")

    try:
        OperatorToolAuditLedger.set_store(store)
        git_tool = GitStatusInspectTool()
        git_tool.execute()

        # Flush async task created by OperatorToolAuditLedger.record
        import asyncio
        await asyncio.sleep(0.15)

        rows = await store.query_events(limit=5, tool_name="git_status_inspect")
        assert len(rows) >= 1
        target_id = rows[0]["event_id"]

        async with store.pool.acquire() as conn:
            with pytest.raises(asyncpg.PostgresError, match="strictly prohibited"):
                await conn.execute(
                    "UPDATE operator_tool_audit_events SET outcome = 'ALLOWED' WHERE event_id = $1::uuid;",
                    target_id,
                )
            with pytest.raises(asyncpg.PostgresError, match="strictly prohibited"):
                await conn.execute(
                    "DELETE FROM operator_tool_audit_events WHERE event_id = $1::uuid;",
                    target_id,
                )
    finally:
        await store.disconnect()


@pytest.mark.asyncio
async def test_worker_thread_tool_audit_persists_on_postgres_owner_loop():
    import asyncio

    dsn = os.getenv(
        "POSTGRES_URL",
        "postgresql://azark_user:dev_secret_password_2026@localhost:15432/azark_db",
    )
    store = PostgresToolAuditStore(dsn=dsn)
    await store.connect()
    if store.pool is None:
        pytest.skip("PostgreSQL instance on localhost:15432 is not reachable.")

    previous_store = OperatorToolAuditLedger._store
    event = ToolExecutionAuditEvent(
        task_id=f"worker-loop-{os.getpid()}",
        action_id="worker-thread-regression",
        tool_name="cross_thread_audit_regression",
        risk_level="LOW",
        outcome=ToolAuditOutcome.ALLOWED,
    )
    try:
        assert store.owning_loop is asyncio.get_running_loop()
        OperatorToolAuditLedger.set_store(store)
        await asyncio.to_thread(OperatorToolAuditLedger.record, event)

        persisted = []
        for _ in range(30):
            persisted = await store.query_events(
                limit=10,
                task_id=event.task_id,
                tool_name=event.tool_name,
            )
            if any(row["event_id"] == str(event.event_id) for row in persisted):
                break
            await asyncio.sleep(0.05)

        assert any(row["event_id"] == str(event.event_id) for row in persisted)
    finally:
        OperatorToolAuditLedger.set_store(previous_store)
        await store.disconnect()
