import asyncio
from uuid import uuid4
import pytest

from core.agents.runtime_contract import (
    AgentExecutionMode,
    AgentPermissionRequest,
    AgentTask,
)
from core.security.execution_context import (
    TrustedExecutionRegistry,
    generate_action_fingerprint,
)
from core.security.policy_gate import PolicyGate, PendingApprovalStore
from core.security.permission_bridge import AgentPermissionBridge


@pytest.fixture
def bridge_setup():
    registry = TrustedExecutionRegistry()
    store = PendingApprovalStore()
    gate = PolicyGate(registry=registry, store=store)
    bridge = AgentPermissionBridge(policy_gate=gate, default_timeout_seconds=2.0)
    return bridge, gate, store, registry


@pytest.mark.asyncio
async def test_read_only_plan_blocks_destructive_tool(bridge_setup):
    bridge, gate, store, registry = bridge_setup
    task = AgentTask(
        task_id=uuid4(),
        trace_id="trc-01",
        instruction="Read only audit",
        workspace_dir="/workspace/AZARK/backend/azark_backend/azark_workspace",
        execution_mode=AgentExecutionMode.READ_ONLY_PLAN
    )
    req = AgentPermissionRequest(
        session_id="sess-ro",
        transport_request_id=1,
        tool_name="write_file",
        tool_arguments={"path": "test.txt"}
    )
    approved, grant_id, outcome = await bridge.evaluate_request(task, "sess-ro", req)
    assert approved is False
    assert grant_id is None
    assert outcome == "deny"


@pytest.mark.asyncio
async def test_read_only_plan_permits_safe_tool(bridge_setup):
    bridge, gate, store, registry = bridge_setup
    task = AgentTask(
        task_id=uuid4(),
        trace_id="trc-02",
        instruction="Read only audit",
        workspace_dir="/workspace/AZARK/backend/azark_backend/azark_workspace",
        execution_mode=AgentExecutionMode.READ_ONLY_PLAN
    )
    req = AgentPermissionRequest(
        session_id="sess-ro",
        transport_request_id=2,
        tool_name="read_file",
        tool_arguments={"path": "test.txt"}
    )
    approved, grant_id, outcome = await bridge.evaluate_request(task, "sess-ro", req)
    assert approved is True
    assert outcome == "allow_once"


@pytest.mark.asyncio
async def test_sandbox_write_operator_approval_lifecycle(bridge_setup):
    bridge, gate, store, registry = bridge_setup
    task_id = uuid4()
    task = AgentTask(
        task_id=task_id,
        trace_id="trc-03",
        instruction="Modify project file",
        workspace_dir="/workspace/AZARK/backend/azark_backend/azark_workspace",
        execution_mode=AgentExecutionMode.SANDBOX_WRITE
    )
    req_args = {"path": "src/main.py", "content": "print('hello')"}
    _, fp = bridge.normalize_and_fingerprint(task, 101, "write_file", req_args)

    req = AgentPermissionRequest(
        session_id="sess-rw",
        transport_request_id=101,
        tool_name="write_file",
        tool_arguments=req_args,
        action_fingerprint=fp
    )

    # شبیه‌سازی تأیید موازی توسط اپراتور از طریق داشبورد
    async def operator_approves():
        await asyncio.sleep(0.05)
        return await bridge.resolve_pending_request(
            request_id="101",
            action="approve",
            task_id=str(task_id)
        )

    task_eval = asyncio.create_task(bridge.evaluate_request(task, "sess-rw", req))
    task_op = asyncio.create_task(operator_approves())

    approved, grant_id, outcome = await task_eval
    grant = await task_op

    assert approved is True
    assert outcome == "allow_once"
    assert grant_id == grant.grant_id
    assert grant.tool_name == "write_file"
    assert grant.is_consumed is False


@pytest.mark.asyncio
async def test_sandbox_write_timeout_fails_closed(bridge_setup):
    bridge, gate, store, registry = bridge_setup
    task = AgentTask(
        task_id=uuid4(),
        trace_id="trc-04",
        instruction="Slow operator",
        workspace_dir="/workspace/AZARK/backend/azark_backend/azark_workspace",
        execution_mode=AgentExecutionMode.SANDBOX_WRITE
    )
    req = AgentPermissionRequest(
        session_id="sess-rw",
        transport_request_id=999,
        tool_name="bash",
        tool_arguments={"command": "ls"}
    )
    # Bridge سقف زمانی ۲ ثانیه‌ای دارد و اپراتور پاسخی نمی‌دهد
    approved, grant_id, outcome = await bridge.evaluate_request(task, "sess-rw", req)
    assert approved is False
    assert outcome == "deny"
    assert await store.get_all() == []
