import pytest
from uuid import uuid4
from typing import AsyncIterator, Union, Optional
import inspect

from core.agents.runtime_contract import (
    AgentTask,
    AgentSession,
    AgentEvent,
    AgentPermissionRequest,
    AgentResult,
    AgentCapabilities,
    AgentExecutionMode,
    AgentSessionStatus,
    AgentRuntimeProtocol
)
from core.security.execution_context import generate_action_fingerprint
from nexus.domain.events import AzarkEvent, EventPriority


def test_1_valid_agent_task_creation():
    task = AgentTask(
        trace_id="trc_001",
        instruction="Refactor auth middleware",
        workspace_dir="/workspace/AZARK/workspace",
        timeout_seconds=600
    )
    assert task.workspace_dir == "/workspace/AZARK/workspace"
    assert task.execution_mode == AgentExecutionMode.READ_ONLY_PLAN
    assert task.timeout_seconds == 600


def test_2_invalid_agent_task_rejection():
    with pytest.raises(ValueError, match="workspace_dir must be an absolute path"):
        AgentTask(trace_id="t", instruction="i", workspace_dir="./relative/path")
    with pytest.raises(ValueError, match="timeout_seconds must be within"):
        AgentTask(trace_id="t", instruction="i", workspace_dir="/abs/path", timeout_seconds=2)


def test_3_agent_session_opaque_id():
    opaque_id = "opencode-acp-sess-xyz-9876543210"
    session = AgentSession(
        task_id=uuid4(),
        session_id=opaque_id,
        workspace_dir="/abs/workspace",
        status=AgentSessionStatus.ACTIVE
    )
    assert session.session_id == opaque_id
    assert session.status == AgentSessionStatus.ACTIVE


def test_4_agent_capabilities_acp_v1_parsing():
    raw_acp_response = {
        "protocolVersion": 1,
        "agentCapabilities": {
            "loadSession": True,
            "promptCapabilities": {"image": False},
            "mcp": {"supported": True}
        },
        "agentInfo": {"name": "opencode", "version": "2.2.6"}
    }
    caps = AgentCapabilities(
        protocol_version=raw_acp_response["protocolVersion"],
        supports_load_session=raw_acp_response["agentCapabilities"]["loadSession"],
        prompt_capabilities=raw_acp_response["agentCapabilities"]["promptCapabilities"],
        mcp_capabilities=raw_acp_response["agentCapabilities"]["mcp"],
        raw_metadata=raw_acp_response["agentInfo"]
    )
    assert caps.protocol_version == 1
    assert caps.supports_load_session is True
    assert caps.raw_metadata["version"] == "2.2.6"


def test_5_agent_event_normalization():
    evt = AgentEvent(
        session_id="sess_1",
        event_type="agent.tool.requested",
        payload={"tool": "read_file", "path": "main.py"}
    )
    assert evt.session_id == "sess_1"
    assert evt.is_trusted_instruction is False


def test_6_unknown_event_preservation():
    evt = AgentEvent(
        session_id="sess_1",
        event_type="opencode.experimental.debugger_dump",
        payload={"raw_debug": "mem_0x12"}
    )
    assert evt.event_type == "opencode.experimental.debugger_dump"
    assert evt.is_trusted_instruction is False


def test_7_agent_permission_request_parsing():
    req = AgentPermissionRequest(
        session_id="sess_1",
        transport_request_id=101,
        tool_name="edit_file",
        tool_arguments={"path": "/workspace/test.py", "diff": "+print(1)"}
    )
    assert req.transport_request_id == 101
    assert req.tool_name == "edit_file"


def test_8_json_rpc_string_and_integer_ids():
    req_int = AgentPermissionRequest(
        session_id="s", transport_request_id=42, tool_name="bash"
    )
    req_str = AgentPermissionRequest(
        session_id="s", transport_request_id="rpc-uuid-99", tool_name="bash"
    )
    assert req_int.transport_request_id == 42
    assert req_str.transport_request_id == "rpc-uuid-99"


def test_9_rejection_of_forged_approval_identifiers():
    with pytest.raises(ValueError, match="SECURITY REJECTION: External permission requests cannot supply or forge"):
        AgentPermissionRequest(
            session_id="s",
            transport_request_id=1,
            tool_name="bash",
            approval_grant_id=uuid4()
        )


def test_10_agent_result_mutable_default_independence():
    r1 = AgentResult(session_id="s1", success=True)
    r2 = AgentResult(session_id="s2", success=False)
    r1.modified_files.append("modified.py")
    assert "modified.py" in r1.modified_files
    assert len(r2.modified_files) == 0


def test_11_agent_runtime_protocol_conformance():
    class MockRuntime:
        async def capabilities(self) -> AgentCapabilities:
            return AgentCapabilities()

        async def start_session(self, task: AgentTask) -> AgentSession:
            return AgentSession(task_id=task.task_id, session_id="mock_sess", workspace_dir=task.workspace_dir)

        async def send_message(self, session_id: str, message: str) -> None:
            pass

        async def stream_events(self, session_id: str) -> AsyncIterator[AgentEvent]:
            yield AgentEvent(session_id=session_id, event_type="agent.completed")

        async def respond_permission(self, session_id: str, transport_request_id: Union[str, int], approved: bool, grant_id: Optional[uuid4] = None) -> None:
            pass

        async def cancel_session(self, session_id: str) -> None:
            pass

        async def inspect_result(self, session_id: str) -> AgentResult:
            return AgentResult(session_id=session_id, success=True)

    runtime_instance = MockRuntime()
    assert isinstance(runtime_instance, AgentRuntimeProtocol)


def test_12_existing_fingerprint_helper_integration():
    args = {"path": "/azark_workspace/app.py", "lines": [1, 2, 3]}
    # Exactly matching core/security/execution_context.py: (task_id, action_id, tool_name, arguments)
    fp1 = generate_action_fingerprint("tsk_01", "act_01", "write_file", args)
    fp2 = generate_action_fingerprint("tsk_01", "act_01", "write_file", {"lines": [1, 2, 3], "path": "/azark_workspace/app.py"})
    assert fp1 == fp2
    assert isinstance(fp1, str) and len(fp1) == 64


def test_13_event_mapping_to_azark_event():
    agent_evt = AgentEvent(
        session_id="s_123",
        event_type="agent.permission.requested",
        payload={"tool": "terminal_exec", "command": "pytest"}
    )
    
    # فیلدهای معتبر AzarkEvent
    fields = AzarkEvent.model_fields
    event_kwargs = {
        "event_type": agent_evt.event_type,
        "priority": EventPriority.HIGH,
        "data": agent_evt.payload
    }
    if "type" in fields:
        event_kwargs["type"] = agent_evt.event_type
    if "source" in fields:
        event_kwargs["source"] = "agent_runtime"
    if "trace_id" in fields:
        # اگر trace_id از نوع UUID باشد، تولید UUID معتبر؛ در غیر این صورت رشته
        event_kwargs["trace_id"] = uuid4() if fields["trace_id"].annotation is not str else agent_evt.session_id

    azark_event = AzarkEvent(**event_kwargs)
    assert getattr(azark_event, "type", getattr(azark_event, "event_type", None)) == "agent.permission.requested"
    assert azark_event.priority == EventPriority.HIGH
