from __future__ import annotations

import json
import re
import sys
import types
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import pytest

from core.operator.mcp_toolset_bridge import build_readonly_mcp_toolsets
from core.security.execution_context import (
    TrustedExecutionContext,
    TrustedExecutionRegistry,
    generate_action_fingerprint,
)
from core.security.policy_gate import (
    PendingApprovalStore,
    PolicyGate,
    StoredApprovalRequest,
)
from nexus.infrastructure.adapters.mcp_adapter import (
    McpNexusAdapter,
    McpServerRegistration,
)


BACKEND_ROOT = Path(__file__).resolve().parents[2]
REPO_ROOT = Path(__file__).resolve().parents[4]
MCP_CONFIG_PATH = BACKEND_ROOT / "core" / "mcp" / "mcp_servers.json"
AUTOMATION_RO = "automation_ro"
AUTOMATION_RW = "automation_rw"
_DESTRUCTIVE_TOOL_RE = re.compile(r"(delete|remove|credential|secret|password)", re.IGNORECASE)


def _raw_automation_configs() -> dict[str, dict]:
    config = json.loads(MCP_CONFIG_PATH.read_text(encoding="utf-8"))
    return {
        server["server_id"]: server
        for server in config["servers"]
        if server.get("server_id") in {AUTOMATION_RO, AUTOMATION_RW}
    }


def _allowed_tool(server_id: str) -> str:
    tools = _raw_automation_configs()[server_id]["allowed_tools"]
    assert tools, f"{server_id} must have a non-empty allowlist"
    return tools[0]


def test_automation_config_integrity() -> None:
    configs = _raw_automation_configs()

    assert set(configs) == {AUTOMATION_RO, AUTOMATION_RW}

    ro = configs[AUTOMATION_RO]
    assert ro["enabled"] is True
    assert ro["read_only"] is True
    assert len(ro["allowed_tools"]) == 14
    assert len(set(ro["allowed_tools"])) == 14

    rw = configs[AUTOMATION_RW]
    assert rw["enabled"] is True
    assert rw["read_only"] is False
    assert len(rw["allowed_tools"]) == 8
    assert len(set(rw["allowed_tools"])) == 8

    for server_id, config in configs.items():
        tools = config["allowed_tools"]
        assert isinstance(tools, list) and tools, server_id
        assert all(isinstance(tool, str) and tool.strip() for tool in tools), server_id
        assert all(tool.strip() != "*" for tool in tools), server_id
        for tool in tools:
            assert not _DESTRUCTIVE_TOOL_RE.search(tool), (
                f"destructive/credential tool {tool!r} must not appear in {server_id} allowlist"
            )


class _FakeStdioTransport:
    def __init__(self, *, command: str, args: list[str], env: dict[str, str]):
        self.command = command
        self.args = args


class _FakeFilteredToolset:
    def __init__(self, transport: _FakeStdioTransport, timeout: float):
        self.transport = transport
        self.timeout = timeout
        self._predicate = None

    def filtered(self, predicate):
        self._predicate = predicate
        return self


def test_readonly_toolsets_exclude_automation_rw(monkeypatch) -> None:
    raw_rw = _raw_automation_configs()[AUTOMATION_RW]
    assert raw_rw["enabled"] is True
    assert raw_rw["read_only"] is False

    rw_probe = {
        "server_id": AUTOMATION_RW,
        "transport": "stdio",
        "command": sys.executable,
        "args": ["-c", "pass"],
        "cwd": str(REPO_ROOT),
        "env": {},
        "read_only": False,
        "allowed_tools": list(raw_rw["allowed_tools"]),
        "timeout": 1.0,
    }
    ro_probe = {
        "server_id": "readonly_filter_probe",
        "transport": "stdio",
        "command": sys.executable,
        "args": [],
        "cwd": str(REPO_ROOT),
        "env": {},
        "read_only": True,
        "allowed_tools": ["read_status"],
        "timeout": 1.0,
    }

    fake_mcp = types.ModuleType("pydantic_ai.mcp")
    fake_mcp.MCPToolset = _FakeFilteredToolset
    fake_mcp.StdioTransport = _FakeStdioTransport
    fake_package = types.ModuleType("pydantic_ai")
    fake_package.__path__ = []
    fake_package.mcp = fake_mcp
    monkeypatch.setitem(sys.modules, "pydantic_ai", fake_package)
    monkeypatch.setitem(sys.modules, "pydantic_ai.mcp", fake_mcp)

    toolsets = build_readonly_mcp_toolsets(server_configs=[rw_probe, ro_probe])

    returned = {
        (toolset.transport.command, tuple(toolset.transport.args)) for toolset in toolsets
    }
    assert (rw_probe["command"], tuple(rw_probe["args"])) not in returned
    # Positive control: the read-only probe still yields a toolset.
    assert any(
        toolset.transport.command == sys.executable and toolset.transport.args == []
        for toolset in toolsets
    )


class _CaptureEventBus:
    def __init__(self) -> None:
        self.events = []

    async def publish(self, event) -> None:
        self.events.append(event)


class _MockMcpClient:
    def __init__(self) -> None:
        self.calls = []

    async def call_tool(self, tool_name: str, *, arguments: dict, read_timeout_seconds: float):
        self.calls.append((tool_name, arguments))
        return SimpleNamespace(
            content=[{"type": "text", "text": '{"ok": true}'}],
            isError=False,
        )


def _mock_adapter(monkeypatch, event_bus: _CaptureEventBus, server_id: str):
    configs = _raw_automation_configs()
    raw = configs[server_id]
    client = _MockMcpClient()
    adapter = McpNexusAdapter(event_bus=event_bus)
    adapter.register_server(
        McpServerRegistration(
            server_id=server_id,
            transport="stdio",
            command=[sys.executable, "-c", "pass"],
            allowed_tools=list(raw["allowed_tools"]),
            read_only=bool(raw["read_only"]),
        )
    )

    async def mock_stdio_client(spec, action_fn):
        assert spec.transport == "stdio"
        return await action_fn(client)

    monkeypatch.setattr(adapter, "_with_sdk_client", mock_stdio_client)
    return adapter, client


def _blocked_reasons(event_bus: _CaptureEventBus) -> list[str]:
    return [
        event.data["reason"]
        for event in event_bus.events
        if event.type == "mcp.tool.blocked"
    ]


def _make_issued_grant_context(
    registry: TrustedExecutionRegistry,
    tool_name: str,
    arguments: dict,
) -> TrustedExecutionContext:
    # Tier 4 tools are denied at the PolicyGate layer, so the dashboard
    # approval path can no longer mint a grant for them. Issue a grant
    # directly via the registry to simulate a valid grant reaching the
    # adapter, whose allowlist must still reject the tool.
    task_id = "automation-issued-grant-task"
    action_id = f"automation-issued-grant-{uuid4()}"
    fingerprint = generate_action_fingerprint(task_id, action_id, tool_name, arguments)
    grant = registry.issue_grant(
        tool_name=tool_name,
        task_id=task_id,
        action_id=action_id,
        fingerprint=fingerprint,
    )
    return TrustedExecutionContext(
        task_id=task_id,
        action_id=action_id,
        tool_name=tool_name,
        action_fingerprint=fingerprint,
        approval_grant_id=grant.grant_id,
        registry=registry,
    )


async def _approve_mcp_tool(
    gate: PolicyGate,
    store: PendingApprovalStore,
    registry: TrustedExecutionRegistry,
    tool_name: str,
    arguments: dict,
) -> TrustedExecutionContext:
    task_id = "automation-approved-task"
    request_id = f"automation-request-{uuid4()}"
    fingerprint = generate_action_fingerprint(task_id, request_id, tool_name, arguments)
    request = StoredApprovalRequest(
        request_id=request_id,
        task_id=task_id,
        session_id="automation-policy-session",
        tool_name=tool_name,
        tool_arguments=arguments,
        action_fingerprint=fingerprint,
    )
    await store.add_request(request)
    grant = await gate.process_dashboard_decision(
        request_id=request_id,
        action="approve",
        decided_by="automation-test",
    )
    assert grant is not None
    return TrustedExecutionContext(
        task_id=task_id,
        action_id=request_id,
        tool_name=tool_name,
        action_fingerprint=fingerprint,
        approval_grant_id=grant.grant_id,
        registry=registry,
    )


def _make_unknown_context(
    registry: TrustedExecutionRegistry,
    tool_name: str,
    arguments: dict,
) -> TrustedExecutionContext:
    task_id = "automation-invalid-grant-task"
    action_id = "automation-invalid-grant-action"
    fingerprint = generate_action_fingerprint(task_id, action_id, tool_name, arguments)
    return TrustedExecutionContext(
        task_id=task_id,
        action_id=action_id,
        tool_name=tool_name,
        action_fingerprint=fingerprint,
        approval_grant_id=uuid4(),
        registry=registry,
    )


@pytest.fixture
def policy_gate_runtime(tmp_path):
    storage_path = str(tmp_path / "automation-policy.sqlite3")
    registry = TrustedExecutionRegistry(storage_path=storage_path)
    store = PendingApprovalStore(storage_path=storage_path)
    gate = PolicyGate(registry=registry, store=store)
    yield gate, store, registry
    store.close()
    registry.close()


@pytest.mark.asyncio
async def test_automation_rw_without_grant_fails_closed(monkeypatch, policy_gate_runtime) -> None:
    event_bus = _CaptureEventBus()
    adapter, client = _mock_adapter(monkeypatch, event_bus, AUTOMATION_RW)
    tool_name = _allowed_tool(AUTOMATION_RW)

    result = await adapter.execute(
        "call_tool",
        {"server_id": AUTOMATION_RW, "tool_name": tool_name, "arguments": {}},
    )

    assert result.success is False
    assert _blocked_reasons(event_bus)[-1] == "missing_policy_gate_grant"
    assert client.calls == []


@pytest.mark.asyncio
async def test_automation_rw_with_invalid_grant_fails_closed(monkeypatch, policy_gate_runtime) -> None:
    _, _, registry = policy_gate_runtime
    event_bus = _CaptureEventBus()
    adapter, client = _mock_adapter(monkeypatch, event_bus, AUTOMATION_RW)
    tool_name = _allowed_tool(AUTOMATION_RW)
    arguments: dict = {}
    context = _make_unknown_context(registry, f"mcp:{AUTOMATION_RW}:{tool_name}", arguments)

    result = await adapter.execute(
        "call_tool",
        {
            "server_id": AUTOMATION_RW,
            "tool_name": tool_name,
            "arguments": arguments,
            "execution_context": context,
        },
    )

    assert result.success is False
    assert _blocked_reasons(event_bus)[-1] == "invalid_policy_gate_grant"
    assert client.calls == []


@pytest.mark.asyncio
async def test_automation_non_allowlisted_destructive_tool_rejected_with_valid_grant(
    monkeypatch, policy_gate_runtime
) -> None:
    gate, store, registry = policy_gate_runtime
    event_bus = _CaptureEventBus()
    adapter, client = _mock_adapter(monkeypatch, event_bus, AUTOMATION_RW)
    assert "delete_workflow" not in _raw_automation_configs()[AUTOMATION_RW]["allowed_tools"]
    context = _make_issued_grant_context(
        registry, f"mcp:{AUTOMATION_RW}:delete_workflow", {}
    )
    assert context.approval_grant_id is not None
    assert registry.get_grant(context.approval_grant_id) is not None

    result = await adapter.execute(
        "call_tool",
        {
            "server_id": AUTOMATION_RW,
            "tool_name": "delete_workflow",
            "arguments": {},
            "execution_context": context,
        },
    )

    assert result.success is False
    assert _blocked_reasons(event_bus)[-1] == "tool_not_allowlisted"
    assert client.calls == []


@pytest.mark.asyncio
async def test_automation_rw_valid_grant_succeeds_once_and_blocks_replay(
    monkeypatch, policy_gate_runtime
) -> None:
    gate, store, registry = policy_gate_runtime
    event_bus = _CaptureEventBus()
    adapter, client = _mock_adapter(monkeypatch, event_bus, AUTOMATION_RW)
    tool_name = _allowed_tool(AUTOMATION_RW)
    arguments: dict = {}
    context = await _approve_mcp_tool(
        gate, store, registry, f"mcp:{AUTOMATION_RW}:{tool_name}", arguments
    )
    grant_id = context.approval_grant_id

    first = await adapter.execute(
        "call_tool",
        {
            "server_id": AUTOMATION_RW,
            "tool_name": tool_name,
            "arguments": arguments,
            "execution_context": context,
        },
    )
    replay = await adapter.execute(
        "call_tool",
        {
            "server_id": AUTOMATION_RW,
            "tool_name": tool_name,
            "arguments": arguments,
            "execution_context": context,
        },
    )

    assert first.success is True, first.error
    assert replay.success is False
    assert context.approval_grant_id == grant_id
    assert _blocked_reasons(event_bus)[-1] == "invalid_policy_gate_grant"
    assert client.calls == [(tool_name, arguments)]


@pytest.mark.asyncio
async def test_automation_ro_allowed_tool_runs_without_grant(monkeypatch, policy_gate_runtime) -> None:
    event_bus = _CaptureEventBus()
    adapter, client = _mock_adapter(monkeypatch, event_bus, AUTOMATION_RO)
    tool_name = _allowed_tool(AUTOMATION_RO)

    result = await adapter.execute(
        "call_tool",
        {"server_id": AUTOMATION_RO, "tool_name": tool_name, "arguments": {}},
    )

    assert result.success is True, result.error
    assert client.calls == [(tool_name, {})]
