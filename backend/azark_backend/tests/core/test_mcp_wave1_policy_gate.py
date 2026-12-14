from __future__ import annotations

import json
import sys
import types
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import pytest

from core.operator.mcp_toolset_bridge import (
    build_readonly_mcp_toolsets,
    load_mcp_server_configs,
)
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
WAVE1_SERVER_IDS = {"git_rw", "postgres_rw", "qdrant_rw", "neo4j_rw"}
READONLY_MUTATING_TOOLS = {
    "git_commit",
    "qdrant-store",
    "write_neo4j_cypher",
}


def _raw_wave1_configs() -> dict[str, dict]:
    config = json.loads(MCP_CONFIG_PATH.read_text(encoding="utf-8"))
    return {
        server["server_id"]: server
        for server in config["servers"]
        if server.get("server_id") in WAVE1_SERVER_IDS
    }


def _load_wave1_configs() -> list[dict]:
    return [
        config
        for config in load_mcp_server_configs(config_path=MCP_CONFIG_PATH)
        if config["server_id"] in WAVE1_SERVER_IDS
    ]


def test_wave1_config_has_exact_allowlists_and_expected_modes() -> None:
    configs = _raw_wave1_configs()

    assert set(configs) == WAVE1_SERVER_IDS
    for server_id, config in configs.items():
        assert config["enabled"] is True, server_id
        assert config["read_only"] is False, server_id
        tools = config["allowed_tools"]
        assert isinstance(tools, list) and tools, server_id
        assert all(isinstance(tool, str) and tool.strip() for tool in tools), server_id
        assert all(tool.strip() != "*" for tool in tools), server_id

    assert "git_reset" not in configs["git_rw"]["allowed_tools"]


def test_wrapper_servers_fail_closed_until_wrapper_root_is_set(monkeypatch) -> None:
    monkeypatch.setenv("AZARK_WORKSPACE_ROOT", str(REPO_ROOT))
    monkeypatch.delenv("AZARK_MCP_WRAPPER_ROOT", raising=False)

    unloaded = _load_wave1_configs()
    assert not WAVE1_SERVER_IDS.intersection(
        config["server_id"] for config in unloaded
    )

    monkeypatch.setenv("AZARK_MCP_WRAPPER_ROOT", "/mock/azark/mcp-wrappers")
    loaded = _load_wave1_configs()
    assert WAVE1_SERVER_IDS.issubset(
        {config["server_id"] for config in loaded}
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

    def allows(self, tool_name: str) -> bool:
        assert self._predicate is not None
        return self._predicate(None, SimpleNamespace(name=tool_name))


def test_readonly_toolsets_exclude_wave1_and_mutating_tools(
    monkeypatch,
) -> None:
    monkeypatch.setenv("AZARK_WORKSPACE_ROOT", str(REPO_ROOT))
    monkeypatch.setenv("AZARK_MCP_WRAPPER_ROOT", "/mock/azark/mcp-wrappers")
    monkeypatch.setenv("AZARK_MCP_NODE_ROOT", "/mock/azark/node")

    configs = load_mcp_server_configs(config_path=MCP_CONFIG_PATH)
    wave1_configs = [
        config for config in configs if config["server_id"] in WAVE1_SERVER_IDS
    ]
    assert {config["server_id"] for config in wave1_configs} == WAVE1_SERVER_IDS
    assert all(config["read_only"] is False for config in wave1_configs)

    readonly_probe = {
        "server_id": "readonly_filter_probe",
        "transport": "stdio",
        "command": sys.executable,
        "args": [],
        "cwd": str(REPO_ROOT),
        "env": {},
        "read_only": True,
        "allowed_tools": sorted(READONLY_MUTATING_TOOLS | {"read_status"}),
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

    toolsets = build_readonly_mcp_toolsets(
        server_configs=[*configs, readonly_probe]
    )
    wave1_commands = {
        (config["command"], tuple(config["args"]))
        for config in wave1_configs
    }
    returned_commands = {
        (toolset.transport.command, tuple(toolset.transport.args))
        for toolset in toolsets
    }

    assert wave1_commands.isdisjoint(returned_commands)
    assert any(
        toolset.transport.command == sys.executable
        and toolset.transport.args == []
        for toolset in toolsets
    )
    for toolset in toolsets:
        for tool_name in READONLY_MUTATING_TOOLS | {"query"}:
            assert toolset.allows(tool_name) is False


class _CaptureEventBus:
    def __init__(self) -> None:
        self.events = []

    async def publish(self, event) -> None:
        self.events.append(event)


class _MockMcpClient:
    def __init__(self) -> None:
        self.calls = []

    async def call_tool(
        self,
        tool_name: str,
        *,
        arguments: dict,
        read_timeout_seconds: float,
    ):
        self.calls.append((tool_name, arguments))
        return SimpleNamespace(
            content=[{"type": "text", "text": '{"ok": true}'}],
            isError=False,
        )


def _mock_stdio_adapter(monkeypatch, event_bus: _CaptureEventBus):
    client = _MockMcpClient()
    adapter = McpNexusAdapter(event_bus=event_bus)
    git_config = _raw_wave1_configs()["git_rw"]
    adapter.register_server(
        McpServerRegistration(
            server_id="git_rw",
            transport="stdio",
            command=[sys.executable, "-c", "pass"],
            allowed_tools=git_config["allowed_tools"],
            read_only=False,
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


def _make_unknown_context(
    registry: TrustedExecutionRegistry,
    tool_name: str,
    arguments: dict,
) -> TrustedExecutionContext:
    task_id = "wave1-invalid-grant-task"
    action_id = "wave1-invalid-grant-action"
    fingerprint = generate_action_fingerprint(
        task_id, action_id, tool_name, arguments
    )
    return TrustedExecutionContext(
        task_id=task_id,
        action_id=action_id,
        tool_name=tool_name,
        action_fingerprint=fingerprint,
        approval_grant_id=uuid4(),
        registry=registry,
    )


def _make_issued_grant_context(
    registry: TrustedExecutionRegistry,
    tool_name: str,
    arguments: dict,
) -> TrustedExecutionContext:
    # Tier 4 tools are denied at the PolicyGate layer, so the dashboard
    # approval path can no longer mint a grant for them. Issue a grant
    # directly via the registry to simulate a valid grant reaching the
    # adapter, whose allowlist must still reject the tool.
    task_id = "wave1-issued-grant-task"
    action_id = f"wave1-issued-grant-{uuid4()}"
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
    task_id = "wave1-approved-task"
    request_id = f"wave1-request-{uuid4()}"
    fingerprint = generate_action_fingerprint(
        task_id, request_id, tool_name, arguments
    )
    request = StoredApprovalRequest(
        request_id=request_id,
        task_id=task_id,
        session_id="wave1-policy-session",
        tool_name=tool_name,
        tool_arguments=arguments,
        action_fingerprint=fingerprint,
    )
    await store.add_request(request)
    grant = await gate.process_dashboard_decision(
        request_id=request_id,
        action="approve",
        decided_by="wave1-test",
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


@pytest.fixture
def policy_gate_runtime(tmp_path):
    storage_path = str(tmp_path / "mcp-policy.sqlite3")
    registry = TrustedExecutionRegistry(storage_path=storage_path)
    store = PendingApprovalStore(storage_path=storage_path)
    gate = PolicyGate(registry=registry, store=store)
    yield gate, store, registry
    store.close()
    registry.close()


@pytest.mark.asyncio
async def test_mcp_mutation_without_grant_fails_closed(
    monkeypatch, policy_gate_runtime
) -> None:
    event_bus = _CaptureEventBus()
    adapter, client = _mock_stdio_adapter(monkeypatch, event_bus)

    result = await adapter.execute(
        "call_tool",
        {
            "server_id": "git_rw",
            "tool_name": "git_status",
            "arguments": {},
        },
    )

    assert result.success is False
    assert _blocked_reasons(event_bus)[-1] == "missing_policy_gate_grant"
    assert client.calls == []


@pytest.mark.asyncio
async def test_mcp_mutation_with_unknown_grant_fails_closed(
    monkeypatch, policy_gate_runtime
) -> None:
    _, _, registry = policy_gate_runtime
    event_bus = _CaptureEventBus()
    adapter, client = _mock_stdio_adapter(monkeypatch, event_bus)
    tool_name = "mcp:git_rw:git_status"
    arguments = {}
    context = _make_unknown_context(registry, tool_name, arguments)

    result = await adapter.execute(
        "call_tool",
        {
            "server_id": "git_rw",
            "tool_name": "git_status",
            "arguments": arguments,
            "execution_context": context,
        },
    )

    assert result.success is False
    assert _blocked_reasons(event_bus)[-1] == "invalid_policy_gate_grant"
    assert client.calls == []


@pytest.mark.asyncio
async def test_mcp_rejects_unallowlisted_tool_even_with_valid_grant(
    monkeypatch, policy_gate_runtime
) -> None:
    gate, store, registry = policy_gate_runtime
    event_bus = _CaptureEventBus()
    adapter, client = _mock_stdio_adapter(monkeypatch, event_bus)
    tool_name = "mcp:git_rw:git_reset"
    context = _make_issued_grant_context(registry, tool_name, {})

    assert context.approval_grant_id is not None
    assert registry.get_grant(context.approval_grant_id) is not None
    result = await adapter.execute(
        "call_tool",
        {
            "server_id": "git_rw",
            "tool_name": "git_reset",
            "arguments": {},
            "execution_context": context,
        },
    )

    assert result.success is False
    assert _blocked_reasons(event_bus)[-1] == "tool_not_allowlisted"
    assert client.calls == []


@pytest.mark.asyncio
async def test_mcp_policy_gate_grant_succeeds_once_and_blocks_replay(
    monkeypatch, policy_gate_runtime
) -> None:
    gate, store, registry = policy_gate_runtime
    event_bus = _CaptureEventBus()
    adapter, client = _mock_stdio_adapter(monkeypatch, event_bus)
    arguments = {}
    context = await _approve_mcp_tool(
        gate,
        store,
        registry,
        "mcp:git_rw:git_status",
        arguments,
    )
    grant_id = context.approval_grant_id

    first = await adapter.execute(
        "call_tool",
        {
            "server_id": "git_rw",
            "tool_name": "git_status",
            "arguments": arguments,
            "execution_context": context,
        },
    )
    replay = await adapter.execute(
        "call_tool",
        {
            "server_id": "git_rw",
            "tool_name": "git_status",
            "arguments": arguments,
            "execution_context": context,
        },
    )

    assert first.success is True, first.error
    assert replay.success is False
    assert context.approval_grant_id == grant_id
    assert _blocked_reasons(event_bus)[-1] == "invalid_policy_gate_grant"
    assert client.calls == [("git_status", arguments)]
