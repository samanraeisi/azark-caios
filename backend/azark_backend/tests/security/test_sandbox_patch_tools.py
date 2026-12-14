"""
Security boundary and functional tests for R10 Sandbox Patch Tools:
- SandboxReadFileTool (LOW risk, path traversal, symlink escape, sensitive file denylist)
- SandboxProposePatchTool (LOW risk, dry-run unified diff + SHA-256 digest)
- SandboxApplyPatchTool (HIGH risk, PolicyGate TrustedExecutionContext + SHA-256 binding)
"""

from __future__ import annotations

from pathlib import Path

import pytest

from core.agents.runtime_contract import AgentPermissionRequest
from core.security.execution_context import TrustedExecutionContext, TrustedExecutionRegistry
from core.security.policy_gate import PendingApprovalStore, PolicyGate
from core.security.tool_audit import OperatorToolAuditLedger, ToolAuditOutcome
from core.tools.sandbox_patch_tools import (
    SandboxApplyPatchTool,
    SandboxProposePatchTool,
    SandboxReadFileTool,
)


@pytest.fixture(autouse=True)
def _clean_security_state(monkeypatch):
    monkeypatch.setenv("AZARK_AMBIENT_TRUST", "false")
    prev_store = OperatorToolAuditLedger._store
    OperatorToolAuditLedger.set_store(None)
    OperatorToolAuditLedger.clear_memory()
    yield
    OperatorToolAuditLedger.clear_memory()
    OperatorToolAuditLedger.set_store(prev_store)


@pytest.mark.parametrize(
    "blocked_path",
    [
        "../outside.py",
        "/etc/passwd",
        ".env",
        ".env.production",
        "config/id_rsa",
        "certs/private.pem",
        ".git/config",
    ],
)
def test_sandbox_read_file_blocks_traversal_and_sensitive_files(tmp_path: Path, blocked_path: str):
    ws = tmp_path / "workspace"
    ws.mkdir()
    (tmp_path / "outside.py").write_text("SECRET = 123\n", encoding="utf-8")

    reader = SandboxReadFileTool(workspace_root=ws)
    res = reader.execute(file_path=blocked_path)
    assert res.success is False
    assert res.evidence == "SANDBOX_READ_DENIED"


def test_sandbox_read_file_blocks_symlink_escape(tmp_path: Path):
    ws = tmp_path / "workspace"
    ws.mkdir()
    outside = tmp_path / "host_secret.txt"
    outside.write_text("TOP_SECRET", encoding="utf-8")
    escape_link = ws / "escape.txt"
    escape_link.symlink_to(outside)

    reader = SandboxReadFileTool(workspace_root=ws)
    res = reader.execute(file_path="escape.txt")
    assert res.success is False
    assert "resolves outside sandbox" in (res.error_message or "")


async def _issue_trusted_context(
    *,
    gate: PolicyGate,
    store: PendingApprovalStore,
    sec_reg: TrustedExecutionRegistry,
    task_id: str,
    req_id: str,
    tool_args: dict,
) -> TrustedExecutionContext:
    """Issues a single-use ApprovalGrant through the standard PolicyGate workflow."""
    perm_req = AgentPermissionRequest(
        session_id="test-r10-session",
        transport_request_id=req_id,
        tool_call_id=f"call-{req_id}",
        tool_name="sandbox_apply_patch",
        tool_title="Apply sandbox patch",
        tool_kind="operator_sandbox_action",
        tool_arguments=dict(tool_args),
    )
    await store.add_request(perm_req, task_id=task_id)
    grant = await gate.process_dashboard_decision(
        request_id=req_id,
        action="approve",
        decided_by="owner",
    )
    assert grant is not None
    stored_req = await store.get_request(req_id)
    assert stored_req is not None
    return TrustedExecutionContext(
        task_id=task_id,
        action_id=stored_req.request_id,
        tool_name="sandbox_apply_patch",
        action_fingerprint=stored_req.action_fingerprint,
        approval_grant_id=grant.grant_id,
        registry=sec_reg,
    )


@pytest.mark.asyncio
async def test_propose_and_apply_patch_security_and_digest_binding(tmp_path: Path):
    ws = tmp_path / "workspace"
    ws.mkdir()
    target_file = ws / "strategy.py"
    original_code = "def compute_risk(balance: float) -> float:\n    return balance * 0.05\n"
    target_file.write_text(original_code, encoding="utf-8")

    reader = SandboxReadFileTool(workspace_root=ws)
    proposer = SandboxProposePatchTool(workspace_root=ws)
    applier = SandboxApplyPatchTool(workspace_root=ws)

    # 1. Read bounded file slice
    read_res = reader.execute(file_path="strategy.py", start_line=1, end_line=10)
    assert read_res.success is True
    assert "0.05" in read_res.data["content"]

    # 2. Dry-run patch proposal -> produces Unified Diff & SHA-256 without modifying disk
    prop_res = proposer.execute(
        file_path="strategy.py",
        expected_original="    return balance * 0.05",
        replacement_content="    return balance * 0.01",
    )
    assert prop_res.success is True
    patch_sha = prop_res.data["patch_sha256"]
    assert len(patch_sha) == 64
    assert "-    return balance * 0.05" in prop_res.data["unified_diff"]
    assert "+    return balance * 0.01" in prop_res.data["unified_diff"]
    assert target_file.read_text(encoding="utf-8") == original_code

    patch_args = {
        "file_path": "strategy.py",
        "expected_original": "    return balance * 0.05",
        "replacement_content": "    return balance * 0.01",
        "expected_patch_sha256": patch_sha,
    }

    # 3. Apply without TrustedExecutionContext -> BLOCKED_POLICY
    unauth_res = applier.execute(**patch_args)
    assert unauth_res.success is False
    assert unauth_res.evidence == "POLICY_GATE_BLOCKED"

    # 4. Apply with injected user_approved=True -> BLOCKED_INJECTION
    inj_res = applier.execute(user_approved=True, **patch_args)
    assert inj_res.success is False
    assert inj_res.evidence == "POLICY_GATE_BLOCKED"

    sec_reg = TrustedExecutionRegistry()
    approval_store = PendingApprovalStore()
    gate = PolicyGate(registry=sec_reg, store=approval_store)

    # 5. Apply with valid grant but wrong expected_patch_sha256 -> rejected
    bad_args = dict(patch_args, expected_patch_sha256="0" * 64)
    ctx_bad = await _issue_trusted_context(
        gate=gate,
        store=approval_store,
        sec_reg=sec_reg,
        task_id="task-r10-bad",
        req_id="req-r10-bad",
        tool_args=bad_args,
    )
    mismatch_res = applier.execute(execution_context=ctx_bad, **bad_args)
    assert mismatch_res.success is False
    assert mismatch_res.evidence == "PATCH_DIGEST_MISMATCH"
    assert target_file.read_text(encoding="utf-8") == original_code

    # 6. Apply with valid grant & matching SHA-256 -> atomic update succeeds & audited
    ctx_ok = await _issue_trusted_context(
        gate=gate,
        store=approval_store,
        sec_reg=sec_reg,
        task_id="task-r10-ok",
        req_id="req-r10-ok",
        tool_args=patch_args,
    )
    ok_res = applier.execute(execution_context=ctx_ok, **patch_args)
    assert ok_res.success is True
    assert ok_res.data["applied"] is True
    assert "0.01" in target_file.read_text(encoding="utf-8")

    audit_events = OperatorToolAuditLedger.get_recent_events(
        task_id="task-r10-ok",
        tool_name="sandbox_apply_patch",
    )
    assert len(audit_events) == 1
    assert audit_events[0]["outcome"] == ToolAuditOutcome.ALLOWED.value
    assert audit_events[0]["approval_grant_id"] == str(ctx_ok.approval_grant_id)
