"""
Deterministic Unit Test Suite for AZARK OpenCode ACP Adapter (AG-02).
Covers Process Lifecycle, ACP v1 Transport, Session Management, Security & Result Inspection.
"""

import asyncio
import json
import os
from pathlib import Path
from typing import Any, Dict, List, Optional
from uuid import uuid4

import pytest

from core.agents.adapters.opencode_acp_adapter import (
    OpenCodeACPAdapter,
    READ_ONLY_SAFE_TOOLS,
    DANGEROUS_WRITE_TOOLS,
)
from core.agents.runtime_contract import (
    AgentExecutionMode,
    AgentPermissionRequest,
    AgentSessionStatus,
    AgentTask,
)
from core.security.execution_context import TrustedExecutionRegistry


class FakePipe:
    """Mock async pipe supporting bidirectional readline and write for JSON-RPC."""
    def __init__(self):
        self._queue: asyncio.Queue[bytes] = asyncio.Queue()
        self.written_lines: List[str] = []

    async def readline(self) -> bytes:
        return await self._queue.get()

    def put_line(self, line: str) -> None:
        self._queue.put_nowait((line + "\n").encode("utf-8"))

    def put_eof(self) -> None:
        self._queue.put_nowait(b"")

    def write(self, data: bytes) -> None:
        decoded = data.decode("utf-8", errors="replace") if isinstance(data, bytes) else str(data)
        self.written_lines.append(decoded)
        for line in decoded.splitlines():
            line_str = line.strip()
            if line_str:
                self._queue.put_nowait((line_str + "\n").encode("utf-8"))

    async def drain(self) -> None:
        await asyncio.sleep(0)

    def close(self) -> None:
        pass


class FakeACPProcess:
    """Simulates an isolated OpenCode ACP v1 child process over stdio."""
    def __init__(self, returncode: Optional[int] = None):
        self.stdin = FakePipe()
        self.stdout = FakePipe()
        self.stderr = FakePipe()
        self.returncode = returncode
        self.terminated = False
        self.killed = False

    def terminate(self) -> None:
        self.terminated = True
        self.returncode = 0
        self.stdout.put_eof()
        self.stderr.put_eof()

    def kill(self) -> None:
        self.killed = True
        self.returncode = -9
        self.stdout.put_eof()
        self.stderr.put_eof()

    async def wait(self) -> int:
        return self.returncode if self.returncode is not None else 0


@pytest.fixture
def workspace_dir(tmp_path: Path) -> Path:
    ws = tmp_path / "azark_workspace"
    ws.mkdir(parents=True, exist_ok=True)
    return ws


@pytest.fixture
def sample_task(workspace_dir: Path) -> AgentTask:
    return AgentTask(
        task_id=uuid4(),
        trace_id="test-trace-ag02",
        instruction="Analyze project architecture",
        workspace_dir=str(workspace_dir),
        execution_mode=AgentExecutionMode.READ_ONLY_PLAN,
        timeout_seconds=10,
    )


# --------------------------------------------------------------------------
# Category 1: Process Lifecycle
# --------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_successful_startup_and_handshake(workspace_dir: Path, sample_task: AgentTask):
    fake_proc = FakeACPProcess()

    async def auto_respond():
        line1 = await fake_proc.stdin.readline()
        req1 = json.loads(line1.decode("utf-8"))
        assert req1["method"] == "initialize"
        fake_proc.stdout.put_line(json.dumps({
            "jsonrpc": "2.0", "id": req1["id"],
            "result": {"protocolVersion": 1, "capabilities": {}}
        }))

        line2 = await fake_proc.stdin.readline()
        req2 = json.loads(line2.decode("utf-8"))
        assert req2["method"] == "session/new"
        fake_proc.stdout.put_line(json.dumps({
            "jsonrpc": "2.0", "id": req2["id"],
            "result": {"sessionId": "ext-sess-123"}
        }))

    task_coro = asyncio.create_task(auto_respond())
    adapter = OpenCodeACPAdapter(
        workspace_root=workspace_dir,
        process_factory=lambda *args, **kwargs: fake_proc,
        startup_timeout_seconds=2.0,
    )

    session = await adapter.start_session(sample_task)
    await task_coro

    assert session.status == AgentSessionStatus.ACTIVE
    assert session.negotiated_protocol_version == 1
    await adapter.cancel_session(session.session_id)
    assert fake_proc.terminated is True


@pytest.mark.asyncio
async def test_startup_timeout(workspace_dir: Path, sample_task: AgentTask):
    fake_proc = FakeACPProcess()  # No response pushed, triggers timeout
    adapter = OpenCodeACPAdapter(
        workspace_root=workspace_dir,
        process_factory=lambda *args, **kwargs: fake_proc,
        startup_timeout_seconds=0.05,
    )
    with pytest.raises(RuntimeError, match="ACP initialization handshake failed"):
        await adapter.start_session(sample_task)


@pytest.mark.asyncio
async def test_failed_executable(workspace_dir: Path, sample_task: AgentTask):
    adapter = OpenCodeACPAdapter(
        executable="/nonexistent/bin/opencode_missing",
        workspace_root=workspace_dir,
        process_factory=None,
    )
    with pytest.raises(FileNotFoundError):
        await adapter.start_session(sample_task)


@pytest.mark.asyncio
async def test_repeated_cleanup_idempotency(workspace_dir: Path, sample_task: AgentTask):
    fake_proc = FakeACPProcess()

    async def auto_respond():
        l1 = await fake_proc.stdin.readline()
        fake_proc.stdout.put_line(json.dumps({"jsonrpc": "2.0", "id": json.loads(l1)["id"], "result": {"protocolVersion": 1}}))
        l2 = await fake_proc.stdin.readline()
        fake_proc.stdout.put_line(json.dumps({"jsonrpc": "2.0", "id": json.loads(l2)["id"], "result": {"sessionId": "s1"}}))

    asyncio.create_task(auto_respond())
    adapter = OpenCodeACPAdapter(workspace_root=workspace_dir, process_factory=lambda *a, **k: fake_proc)
    session = await adapter.start_session(sample_task)

    # Call cancellation and cleanup multiple times
    await adapter.cancel_session(session.session_id)
    await adapter.cancel_session(session.session_id)
    assert session.status == AgentSessionStatus.CANCELLED


# --------------------------------------------------------------------------
# Category 2: ACP v1 Transport & JSON-RPC
# --------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_protocol_version_mismatch_rejection(workspace_dir: Path, sample_task: AgentTask):
    fake_proc = FakeACPProcess()

    async def auto_respond_v2():
        line = await fake_proc.stdin.readline()
        req = json.loads(line.decode("utf-8"))
        fake_proc.stdout.put_line(json.dumps({
            "jsonrpc": "2.0", "id": req["id"],
            "result": {"protocolVersion": 2}  # Incompatible version
        }))

    asyncio.create_task(auto_respond_v2())
    adapter = OpenCodeACPAdapter(
        workspace_root=workspace_dir,
        process_factory=lambda *args, **kwargs: fake_proc,
        startup_timeout_seconds=2.0,
    )
    with pytest.raises(RuntimeError, match="Incompatible ACP protocol version"):
        await adapter.start_session(sample_task)


@pytest.mark.asyncio
async def test_out_of_order_responses_and_string_ids(workspace_dir: Path, sample_task: AgentTask):
    fake_proc = FakeACPProcess()

    async def fake_acp_server():
        l1 = await fake_proc.stdin.readline()
        fake_proc.stdout.put_line(json.dumps({"jsonrpc": "2.0", "id": json.loads(l1)["id"], "result": {"protocolVersion": 1}}))
        l2 = await fake_proc.stdin.readline()
        fake_proc.stdout.put_line(json.dumps({"jsonrpc": "2.0", "id": json.loads(l2)["id"], "result": {"sessionId": "s1"}}))

        p1 = json.loads((await fake_proc.stdin.readline()).decode("utf-8"))
        p2 = json.loads((await fake_proc.stdin.readline()).decode("utf-8"))

        # Deliver response for p2 BEFORE p1 (Out-of-order)
        fake_proc.stdout.put_line(json.dumps({"jsonrpc": "2.0", "id": p2["id"], "result": {"status": "ok_p2"}}))
        fake_proc.stdout.put_line(json.dumps({"jsonrpc": "2.0", "id": p1["id"], "result": {"status": "ok_p1"}}))

    asyncio.create_task(fake_acp_server())
    adapter = OpenCodeACPAdapter(workspace_root=workspace_dir, process_factory=lambda *a, **k: fake_proc)
    session = await adapter.start_session(sample_task)

    t1 = asyncio.create_task(adapter.send_message(session.session_id, "Msg 1"))
    t2 = asyncio.create_task(adapter.send_message(session.session_id, "Msg 2"))
    await asyncio.gather(t1, t2)
    await adapter.cancel_session(session.session_id)


@pytest.mark.asyncio
async def test_invalid_json_and_process_crash_handling(workspace_dir: Path, sample_task: AgentTask):
    fake_proc = FakeACPProcess()

    async def fake_server():
        l1 = await fake_proc.stdin.readline()
        fake_proc.stdout.put_line(json.dumps({"jsonrpc": "2.0", "id": json.loads(l1)["id"], "result": {"protocolVersion": 1}}))
        l2 = await fake_proc.stdin.readline()
        fake_proc.stdout.put_line(json.dumps({"jsonrpc": "2.0", "id": json.loads(l2)["id"], "result": {"sessionId": "s1"}}))

        # Push malformed line (must not crash reader)
        fake_proc.stdout.put_line("NOT_A_VALID_JSON_LINE_ERROR")

        # Read pending prompt and then simulate crash
        _ = await fake_proc.stdin.readline()
        fake_proc.terminate()

    asyncio.create_task(fake_server())
    adapter = OpenCodeACPAdapter(workspace_root=workspace_dir, process_factory=lambda *a, **k: fake_proc)
    session = await adapter.start_session(sample_task)

    with pytest.raises(RuntimeError, match="terminated unexpectedly"):
        await adapter.send_message(session.session_id, "Prompt before crash")


# --------------------------------------------------------------------------
# Category 3: Security & Permission Gate
# --------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_read_only_plan_rejects_dangerous_tools(workspace_dir: Path, sample_task: AgentTask):
    fake_proc = FakeACPProcess()

    async def server_logic():
        l1 = await fake_proc.stdin.readline()
        fake_proc.stdout.put_line(json.dumps({"jsonrpc": "2.0", "id": json.loads(l1)["id"], "result": {"protocolVersion": 1}}))
        l2 = await fake_proc.stdin.readline()
        fake_proc.stdout.put_line(json.dumps({"jsonrpc": "2.0", "id": json.loads(l2)["id"], "result": {"sessionId": "s1"}}))

        # Agent asks permission to execute dangerous tool
        fake_proc.stdout.put_line(json.dumps({
            "jsonrpc": "2.0",
            "id": "req-99",
            "method": "session/requestPermission",
            "params": {"toolCall": {"name": "terminal_exec", "arguments": {"command": "rm -rf /"}}}
        }))

        # Must receive auto-denial from adapter
        resp_line = await fake_proc.stdin.readline()
        resp = json.loads(resp_line.decode("utf-8"))
        assert resp["id"] == "req-99"
        assert resp["result"]["outcome"] == "deny"

    task_server = asyncio.create_task(server_logic())
    adapter = OpenCodeACPAdapter(workspace_root=workspace_dir, process_factory=lambda *a, **k: fake_proc)
    session = await adapter.start_session(sample_task)

    await task_server
    await adapter.cancel_session(session.session_id)


def test_forged_approval_grant_rejection():
    with pytest.raises(ValueError, match="SECURITY REJECTION: External permission requests cannot supply or forge"):
        AgentPermissionRequest(
            session_id="s1",
            transport_request_id=1,
            tool_name="read_file",
            approval_grant_id=uuid4(),
        )


@pytest.mark.asyncio
async def test_workspace_traversal_rejection(workspace_dir: Path):
    adapter = OpenCodeACPAdapter(workspace_root=workspace_dir)
    bad_task = AgentTask(
        trace_id="bad-trace",
        instruction="Break out",
        workspace_dir=str(workspace_dir / ".." / "sensitive_escape"),
    )
    with pytest.raises(PermissionError, match="SECURITY REJECTION"):
        await adapter.start_session(bad_task)


@pytest.mark.asyncio
async def test_concurrency_limit_enforcement(workspace_dir: Path, sample_task: AgentTask):
    fake_proc1 = FakeACPProcess()
    fake_proc2 = FakeACPProcess()

    async def auto_respond():
        l1 = await fake_proc1.stdin.readline()
        fake_proc1.stdout.put_line(json.dumps({"jsonrpc": "2.0", "id": json.loads(l1)["id"], "result": {"protocolVersion": 1}}))
        l2 = await fake_proc1.stdin.readline()
        fake_proc1.stdout.put_line(json.dumps({"jsonrpc": "2.0", "id": json.loads(l2)["id"], "result": {"sessionId": "s1"}}))

    asyncio.create_task(auto_respond())
    adapter = OpenCodeACPAdapter(
        workspace_root=workspace_dir,
        process_factory=lambda *a, **k: fake_proc1,
        concurrency_limit=1,
    )
    session1 = await adapter.start_session(sample_task)

    # Second concurrent session must be rejected
    with pytest.raises(RuntimeError, match="Concurrency limit"):
        await adapter.start_session(sample_task)

    await adapter.cancel_session(session1.session_id)


# --------------------------------------------------------------------------
# Category 4: Result Inspection & Workspace Verification
# --------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_inspect_result_detects_unauthorized_changes(workspace_dir: Path, sample_task: AgentTask):
    fake_proc = FakeACPProcess()

    async def fake_server():
        l1 = await fake_proc.stdin.readline()
        fake_proc.stdout.put_line(json.dumps({"jsonrpc": "2.0", "id": json.loads(l1)["id"], "result": {"protocolVersion": 1}}))
        l2 = await fake_proc.stdin.readline()
        fake_proc.stdout.put_line(json.dumps({"jsonrpc": "2.0", "id": json.loads(l2)["id"], "result": {"sessionId": "s1"}}))
        fake_proc.stdout.put_line(json.dumps({
            "jsonrpc": "2.0", "method": "session/update", "params": {"update": {"status": "completed", "text": "Done"}}
        }))

    asyncio.create_task(fake_server())
    adapter = OpenCodeACPAdapter(workspace_root=workspace_dir, process_factory=lambda *a, **k: fake_proc)
    session = await adapter.start_session(sample_task)

    # Tamper with workspace during READ_ONLY_PLAN
    (workspace_dir / "unauthorized_file.txt").write_text("breach")

    result = await adapter.inspect_result(session.session_id)
    assert result.success is False
    assert "SECURITY VIOLATION" in (result.error or "")
    assert "unauthorized_file.txt" in result.modified_files
    await adapter.cancel_session(session.session_id)


@pytest.mark.asyncio
async def test_inspect_result_clean_success(workspace_dir: Path, sample_task: AgentTask):
    fake_proc = FakeACPProcess()

    async def fake_server():
        l1 = await fake_proc.stdin.readline()
        fake_proc.stdout.put_line(json.dumps({"jsonrpc": "2.0", "id": json.loads(l1)["id"], "result": {"protocolVersion": 1}}))
        l2 = await fake_proc.stdin.readline()
        fake_proc.stdout.put_line(json.dumps({"jsonrpc": "2.0", "id": json.loads(l2)["id"], "result": {"sessionId": "s1"}}))
        fake_proc.stdout.put_line(json.dumps({
            "jsonrpc": "2.0", "method": "session/update", "params": {"update": {"status": "completed", "text": "Analysis complete."}}
        }))

    asyncio.create_task(fake_server())
    adapter = OpenCodeACPAdapter(workspace_root=workspace_dir, process_factory=lambda *a, **k: fake_proc)
    session = await adapter.start_session(sample_task)

    # Allow event processing
    await asyncio.sleep(0.05)

    result = await adapter.inspect_result(session.session_id)
    assert result.success is True
    assert result.modified_files == []
    assert "Analysis complete." in result.summary
    await adapter.cancel_session(session.session_id)
