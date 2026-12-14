import asyncio
import json
from pathlib import Path
from typing import List, Optional
from uuid import uuid4

import pytest

from core.agents.adapters.opencode_acp_adapter import OpenCodeACPAdapter
from core.agents.runtime_contract import AgentExecutionMode, AgentTask
from core.security.execution_context import TrustedExecutionRegistry
from core.security.permission_bridge import AgentPermissionBridge
from core.security.policy_gate import PendingApprovalStore, PolicyGate
from core.tools.base import BaseTool
from core.tools.registry import ToolRegistry
from core.tools.schemas import RiskLevel, ToolContract, ToolResult
from nexus.application.execution import AsyncExecutionEngine
from nexus.application.gateway import NexusGateway
from nexus.application.hermes.core import HermesOrchestrator


class _CriticalWiringProbeTool(BaseTool):
    def __init__(self):
        self.calls = []
        super().__init__()

    @property
    def name(self) -> str:
        return "write_file"

    @property
    def contract(self) -> ToolContract:
        return ToolContract(
            name=self.name,
            description="Critical probe tool for runtime context wiring verification.",
            input_schema={"type": "object", "properties": {"path": {"type": "string"}, "content": {"type": "string"}}},
            output_schema={"type": "object"},
            risk_level=RiskLevel.CRITICAL,
            requires_human_approval=True,
        )

    def _run(self, **kwargs) -> ToolResult:
        self.calls.append(dict(kwargs))
        return ToolResult(success=True, data={"written": kwargs.get("path")}, evidence="wiring-probe-ok")


class _ACPHandshakePipe:
    def __init__(self, stdout_pipe: Optional["_ACPHandshakePipe"] = None):
        self._queue: asyncio.Queue[bytes] = asyncio.Queue()
        self.written_lines: List[str] = []
        self._stdout_pipe = stdout_pipe

    async def readline(self) -> bytes:
        return await self._queue.get()

    def put_line(self, line: str) -> None:
        self._queue.put_nowait((line + "\n").encode("utf-8"))

    def put_eof(self) -> None:
        self._queue.put_nowait(b"")

    def write(self, data: bytes) -> None:
        decoded = data.decode("utf-8", errors="replace") if isinstance(data, bytes) else str(data)
        self.written_lines.append(decoded)
        if self._stdout_pipe is None:
            return
        for raw_line in decoded.splitlines():
            line = raw_line.strip()
            if not line:
                continue
            try:
                msg = json.loads(line)
            except Exception:
                continue
            if "method" in msg and "id" in msg:
                method = msg["method"]
                req_id = msg["id"]
                if method == "initialize":
                    resp = {"jsonrpc": "2.0", "id": req_id, "result": {"protocolVersion": 1, "agentCapabilities": {}}}
                    self._stdout_pipe.put_line(json.dumps(resp))
                elif method == "session/new":
                    resp = {"jsonrpc": "2.0", "id": req_id, "result": {"sessionId": "ses_wiring_01"}}
                    self._stdout_pipe.put_line(json.dumps(resp))

    async def drain(self) -> None:
        await asyncio.sleep(0)

    def close(self) -> None:
        pass


class _FakeACPProcess:
    def __init__(self):
        self.stdout = _ACPHandshakePipe()
        self.stderr = _ACPHandshakePipe()
        self.stdin = _ACPHandshakePipe(stdout_pipe=self.stdout)
        self.returncode: Optional[int] = None

    def terminate(self) -> None:
        self.returncode = 0
        self.stdout.put_eof()
        self.stderr.put_eof()

    def kill(self) -> None:
        self.returncode = -9
        self.stdout.put_eof()
        self.stderr.put_eof()

    async def wait(self) -> int:
        return self.returncode if self.returncode is not None else 0


@pytest.mark.asyncio
async def test_opencode_adapter_wires_permission_bridge_and_trusted_context(monkeypatch, tmp_path: Path):
    monkeypatch.setenv("AZARK_AMBIENT_TRUST", "false")
    ws_dir = tmp_path / "workspace"
    ws_dir.mkdir(parents=True, exist_ok=True)

    sec_reg = TrustedExecutionRegistry()
    store = PendingApprovalStore()
    gate = PolicyGate(registry=sec_reg, store=store)
    bridge = AgentPermissionBridge(policy_gate=gate, default_timeout_seconds=10.0)
    tool_reg = ToolRegistry()
    probe = _CriticalWiringProbeTool()
    tool_reg.register(probe)

    adapter = OpenCodeACPAdapter(
        workspace_root=ws_dir,
        security_registry=sec_reg,
        permission_bridge=bridge,
        tool_registry=tool_reg,
        process_factory=lambda *a, **kw: _FakeACPProcess(),
    )

    task = AgentTask(
        task_id=uuid4(),
        trace_id="trace-wiring-approve",
        instruction="Write verified file",
        execution_mode=AgentExecutionMode.SANDBOX_WRITE,
        workspace_dir=str(ws_dir),
    )

    session = await adapter.start_session(task)
    try:
        req_id = "req_wire_01"
        ctx = adapter._sessions[session.session_id]
        msg = {
            "id": req_id,
            "method": "tools/call",
            "params": {
                "toolCall": {
                    "name": "write_file",
                    "arguments": {"path": "verified.txt", "content": "ok"},
                }
            },
        }
        await adapter._handle_agent_incoming_request(ctx, msg)

        for _ in range(30):
            if await store.get_request(req_id) is not None:
                break
            await asyncio.sleep(0.02)

        grant = await bridge.resolve_pending_request(
            request_id=req_id,
            action="approve",
            decided_by="operator-admin",
            reason="Approved in wiring test",
        )
        assert grant is not None

        if req_id in ctx.permission_tasks:
            await asyncio.wait_for(ctx.permission_tasks[req_id], timeout=3.0)

        assert req_id in ctx.trusted_contexts
        trusted_ctx = ctx.trusted_contexts[req_id]
        assert trusted_ctx.approval_grant_id == grant.grant_id

        res = await adapter.execute_authorized_tool_call(
            session_id=session.session_id,
            transport_request_id=req_id,
            tool_name="write_file",
            raw_arguments={"path": "verified.txt", "content": "ok"},
        )
        assert res.success is True
        assert res.evidence == "wiring-probe-ok"
        assert len(probe.calls) == 1

        replay = await adapter.execute_authorized_tool_call(
            session_id=session.session_id,
            transport_request_id=req_id,
            tool_name="write_file",
            raw_arguments={"path": "verified.txt", "content": "ok"},
        )
        assert replay.success is False
        assert len(probe.calls) == 1
    finally:
        await adapter.cancel_session(session.session_id)


@pytest.mark.asyncio
async def test_opencode_adapter_rejection_blocks_tool_execution(monkeypatch, tmp_path: Path):
    monkeypatch.setenv("AZARK_AMBIENT_TRUST", "false")
    ws_dir = tmp_path / "workspace_rej"
    ws_dir.mkdir(parents=True, exist_ok=True)

    sec_reg = TrustedExecutionRegistry()
    store = PendingApprovalStore()
    gate = PolicyGate(registry=sec_reg, store=store)
    bridge = AgentPermissionBridge(policy_gate=gate, default_timeout_seconds=10.0)
    tool_reg = ToolRegistry()
    probe = _CriticalWiringProbeTool()
    tool_reg.register(probe)

    adapter = OpenCodeACPAdapter(
        workspace_root=ws_dir,
        security_registry=sec_reg,
        permission_bridge=bridge,
        tool_registry=tool_reg,
        process_factory=lambda *a, **kw: _FakeACPProcess(),
    )

    task = AgentTask(
        task_id=uuid4(),
        trace_id="trace-wiring-reject",
        instruction="Attempt rejected write",
        execution_mode=AgentExecutionMode.SANDBOX_WRITE,
        workspace_dir=str(ws_dir),
    )

    session = await adapter.start_session(task)
    try:
        req_id = "req_wire_rej_01"
        eval_task = asyncio.create_task(
            adapter.execute_authorized_tool_call(
                session_id=session.session_id,
                transport_request_id=req_id,
                tool_name="write_file",
                raw_arguments={"path": "blocked.txt", "content": "no"},
            )
        )

        for _ in range(30):
            if await store.get_request(req_id) is not None:
                break
            await asyncio.sleep(0.02)

        await bridge.resolve_pending_request(
            request_id=req_id,
            action="reject",
            decided_by="operator-admin",
            reason="Denied in wiring test",
        )

        res = await asyncio.wait_for(eval_task, timeout=3.0)
        assert res.success is False
        assert "POLICY_GATE_BLOCKED" in (res.evidence or "")
        assert len(probe.calls) == 0
    finally:
        await adapter.cancel_session(session.session_id)


@pytest.mark.asyncio
async def test_hermes_orchestrator_executes_authorized_action_with_trusted_context(monkeypatch, tmp_path: Path):
    monkeypatch.setenv("AZARK_AMBIENT_TRUST", "false")
    sec_reg = TrustedExecutionRegistry()
    store = PendingApprovalStore()
    gate = PolicyGate(registry=sec_reg, store=store)
    bridge = AgentPermissionBridge(policy_gate=gate, default_timeout_seconds=10.0)
    tool_reg = ToolRegistry()
    probe = _CriticalWiringProbeTool()
    tool_reg.register(probe)

    exec_engine = AsyncExecutionEngine(tool_registry=tool_reg, security_registry=sec_reg)
    hermes = HermesOrchestrator(execution_engine=exec_engine, permission_bridge=bridge)

    task = AgentTask(
        task_id=uuid4(),
        trace_id="trace-hermes-auth",
        instruction="Hermes authorized write",
        execution_mode=AgentExecutionMode.SANDBOX_WRITE,
        workspace_dir=str(tmp_path),
    )

    action_id = "act_hermes_01"
    exec_task = asyncio.create_task(
        hermes.execute_authorized_action(
            task=task,
            session_id="sess-hermes-01",
            action_id=action_id,
            tool_name="write_file",
            raw_arguments={"path": "hermes.txt", "content": "verified"},
        )
    )

    for _ in range(30):
        if await store.get_request(action_id) is not None:
            break
        await asyncio.sleep(0.02)

    await bridge.resolve_pending_request(
        request_id=action_id,
        action="approve",
        decided_by="operator-admin",
    )

    res = await asyncio.wait_for(exec_task, timeout=3.0)
    assert res.success is True
    assert len(probe.calls) == 1


def test_nexus_gateway_shares_security_registry_and_bridge():
    gw = NexusGateway()
    assert gw.execution_engine.security_registry is gw.security_registry
    assert gw.runtime_adapter.security_registry is gw.security_registry
    assert gw.runtime_adapter.permission_bridge is gw.permission_bridge
    assert gw.runtime_adapter.tool_registry is gw.tool_registry
    assert gw.hermes.permission_bridge is gw.permission_bridge
