from tests.conftest import TEST_OPERATOR_KEY
"""
Security Hardening Regression Suite for AZK-R6B:
- Out-of-band TrustedExecutionContext forwarding via ToolRegistry & BaseAgent
- Rest API /permissions/decision <-> AgentPermissionBridge future coordination
- Timeout & CancelledError cleanup with orphan grant revocation
"""

import asyncio
from uuid import uuid4

from fastapi.testclient import TestClient
import pytest

from api.server import app
from core.agents.base import AgentConfig, BaseAgent
from core.agents.runtime_contract import (
    AgentExecutionMode,
    AgentPermissionRequest,
    AgentTask,
)
from core.security.execution_context import (
    ApprovalSource,
    TrustedExecutionContext,
    TrustedExecutionRegistry,
    generate_action_fingerprint,
)
from core.security.permission_bridge import AgentPermissionBridge
from core.security.policy_gate import ApprovalStatus, PendingApprovalStore, PolicyGate
from core.tools.base import BaseTool
from core.tools.registry import ToolRegistry
from core.tools.schemas import RiskLevel, ToolContract, ToolResult

AUTH_HEADERS = {"X-AZARK-API-KEY": TEST_OPERATOR_KEY}


class _GuardedRegistryProbeTool(BaseTool):
    def __init__(self):
        self.calls = []
        super().__init__()

    @property
    def name(self) -> str:
        return "guarded_registry_probe"

    @property
    def contract(self) -> ToolContract:
        return ToolContract(
            name=self.name,
            description="High-risk probe tool for ToolRegistry context forwarding tests.",
            input_schema={"type": "object", "properties": {"cmd": {"type": "string"}}},
            output_schema={"type": "object"},
            risk_level=RiskLevel.HIGH,
            requires_human_approval=True,
        )

    def _run(self, **kwargs) -> ToolResult:
        self.calls.append(dict(kwargs))
        return ToolResult(success=True, data={"ran": kwargs.get("cmd")}, evidence="OK")


class _DummyAgent(BaseAgent):
    async def execute(self, *args, **kwargs):
        return None


def _build_valid_context(registry: TrustedExecutionRegistry, tool_name: str, args: dict):
    task_id = str(uuid4())
    action_id = str(uuid4())
    fp = generate_action_fingerprint(task_id, action_id, tool_name, args)
    grant = registry.issue_grant(
        tool_name=tool_name,
        task_id=task_id,
        action_id=action_id,
        fingerprint=fp,
        source=ApprovalSource.DASHBOARD_CONFIRMATION,
        ttl_seconds=300,
    )
    ctx = TrustedExecutionContext(
        task_id=task_id,
        action_id=action_id,
        tool_name=tool_name,
        action_fingerprint=fp,
        approval_grant_id=grant.grant_id,
        registry=registry,
    )
    return ctx, grant


def test_tool_registry_enforces_and_forwards_trusted_execution_context(monkeypatch):
    monkeypatch.setenv("AZARK_AMBIENT_TRUST", "false")
    tool_registry = ToolRegistry()
    probe = _GuardedRegistryProbeTool()
    tool_registry.register(probe)

    # 1. Missing context must fail closed
    res_missing = tool_registry.execute_tool("guarded_registry_probe", cmd="ls")
    assert res_missing.success is False
    assert res_missing.evidence == "POLICY_GATE_BLOCKED"
    assert probe.calls == []

    # 2. Invalid non-TrustedExecutionContext object must fail closed
    res_invalid = tool_registry.execute_tool(
        "guarded_registry_probe",
        execution_context={"forged": True},  # type: ignore[arg-type]
        cmd="ls",
    )
    assert res_invalid.success is False
    assert res_invalid.evidence == "POLICY_GATE_BLOCKED"
    assert probe.calls == []

    # 3. Valid out-of-band TrustedExecutionContext succeeds and consumes grant
    sec_registry = TrustedExecutionRegistry()
    args = {"cmd": "echo safe"}
    ctx, grant = _build_valid_context(sec_registry, "guarded_registry_probe", args)
    res_ok = tool_registry.execute_tool("guarded_registry_probe", execution_context=ctx, **args)
    assert res_ok.success is True
    assert res_ok.data == {"ran": "echo safe"}
    assert probe.calls == [{"cmd": "echo safe"}]
    assert grant.is_consumed is True


def test_base_agent_execute_tool_call_forwards_context_and_revoke_blocks_reuse(monkeypatch):
    monkeypatch.setenv("AZARK_AMBIENT_TRUST", "false")
    tool_registry = ToolRegistry()
    probe = _GuardedRegistryProbeTool()
    tool_registry.register(probe)

    import inspect
    init_kwargs = {
        "config": AgentConfig(agent_id="agent-r6b", name="R6B Probe", role="tester"),
        "tool_registry": tool_registry,
    }
    for pname, param in inspect.signature(BaseAgent.__init__).parameters.items():
        if pname not in ("self", "args", "kwargs") and pname not in init_kwargs and param.default is inspect.Parameter.empty:
            init_kwargs[pname] = None
    agent = _DummyAgent(**init_kwargs)

    sec_registry = TrustedExecutionRegistry()
    args = {"cmd": "uname -a"}
    ctx_revoked, grant_revoked = _build_valid_context(sec_registry, "guarded_registry_probe", args)
    assert sec_registry.revoke_grant(grant_revoked.grant_id, reason="Test revocation") is True
    assert sec_registry.revoke_grant(grant_revoked.grant_id) is False

    blocked_out = agent.execute_tool_call("guarded_registry_probe", args, execution_context=ctx_revoked)
    assert blocked_out["success"] is False
    assert blocked_out["evidence"] == "POLICY_GATE_BLOCKED"

    ctx_valid, grant_valid = _build_valid_context(sec_registry, "guarded_registry_probe", args)
    ok_out = agent.execute_tool_call("guarded_registry_probe", args, execution_context=ctx_valid)
    assert ok_out["success"] is True
    assert ok_out["data"] == {"ran": "uname -a"}
    assert grant_valid.is_consumed is True


@pytest.mark.asyncio
async def test_permission_bridge_timeout_and_cancellation_cleanup():
    registry = TrustedExecutionRegistry()
    store = PendingApprovalStore()
    gate = PolicyGate(registry=registry, store=store)
    bridge = AgentPermissionBridge(policy_gate=gate, default_timeout_seconds=0.05)

    # 1. Timeout transitions to EXPIRED in history and blocks late resolution
    task_to = AgentTask(
        task_id=uuid4(),
        trace_id="trc-r6b-timeout",
        instruction="Timeout test",
        workspace_dir="/workspace/AZARK/backend/azark_backend/azark_workspace",
        execution_mode=AgentExecutionMode.SANDBOX_WRITE,
    )
    req_to_id = f"req-to-{uuid4().hex[:6]}"
    _, fp_to = bridge.normalize_and_fingerprint(task_to, req_to_id, "terminal_exec", {"command": "id"})
    req_to = AgentPermissionRequest(
        session_id="sess-r6b",
        transport_request_id=req_to_id,
        tool_name="terminal_exec",
        tool_arguments={"command": "id"},
        action_fingerprint=fp_to,
    )

    approved, grant_id, outcome = await bridge.evaluate_request(task_to, "sess-r6b", req_to)
    assert approved is False
    assert grant_id is None
    assert outcome == "deny"
    assert await store.get_all_pending() == []
    hist_to = await store.get_request(req_to_id)
    assert hist_to is not None
    assert hist_to.status == ApprovalStatus.EXPIRED
    assert await bridge.resolve_pending_request(req_to_id, "approve") is None

    # 2. Cancellation transitions to FAILED and revokes any late grant
    bridge_cancel = AgentPermissionBridge(policy_gate=gate, default_timeout_seconds=10.0)
    task_cancel = AgentTask(
        task_id=uuid4(),
        trace_id="trc-r6b-cancel",
        instruction="Cancel test",
        workspace_dir="/workspace/AZARK/backend/azark_backend/azark_workspace",
        execution_mode=AgentExecutionMode.SANDBOX_WRITE,
    )
    req_cancel_id = f"req-cn-{uuid4().hex[:6]}"
    _, fp_cn = bridge_cancel.normalize_and_fingerprint(
        task_cancel, req_cancel_id, "write_file", {"path": "a.txt"}
    )
    req_cancel = AgentPermissionRequest(
        session_id="sess-r6b",
        transport_request_id=req_cancel_id,
        tool_name="write_file",
        tool_arguments={"path": "a.txt"},
        action_fingerprint=fp_cn,
    )

    eval_task = asyncio.create_task(bridge_cancel.evaluate_request(task_cancel, "sess-r6b", req_cancel))
    await asyncio.sleep(0.03)
    eval_task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await eval_task

    hist_cn = await store.get_request(req_cancel_id)
    assert hist_cn is not None
    assert hist_cn.status == ApprovalStatus.FAILED
    assert await bridge_cancel.resolve_pending_request(req_cancel_id, "approve") is None


@pytest.mark.asyncio
async def test_permissions_router_decision_wakes_permission_bridge_future():
    with TestClient(app) as client:
        nexus = app.state.nexus
        assert getattr(nexus, "permission_bridge", None) is not None

        task_id = uuid4()
        task = AgentTask(
            task_id=task_id,
            trace_id="trc-r6b-e2e",
            instruction="E2E router bridge test",
            workspace_dir="/workspace/AZARK/backend/azark_backend/azark_workspace",
            execution_mode=AgentExecutionMode.SANDBOX_WRITE,
        )
        req_id = f"req-e2e-{uuid4().hex[:6]}"
        args = {"command": "echo e2e_verified"}
        _, fp = nexus.permission_bridge.normalize_and_fingerprint(task, req_id, "terminal_exec", args)
        perm_req = AgentPermissionRequest(
            session_id="sess-r6b-e2e",
            transport_request_id=req_id,
            tool_name="terminal_exec",
            tool_arguments=args,
            action_fingerprint=fp,
        )

        eval_task = asyncio.create_task(
            nexus.permission_bridge.evaluate_request(task, "sess-r6b-e2e", perm_req)
        )
        await asyncio.sleep(0.05)

        res = await asyncio.to_thread(
            client.post,
            "/api/v1/security/permissions/decision",
            headers=AUTH_HEADERS,
            json={"request_id": req_id, "decision": "approve", "reason": "E2E approval"},
        )
        assert res.status_code == 200
        body = res.json()
        assert body["status"] == "APPROVED"

        approved, grant_id, outcome = await asyncio.wait_for(eval_task, timeout=2.0)
        assert approved is True
        assert outcome == "allow_once"
        assert str(grant_id) == body["grant_id"]
