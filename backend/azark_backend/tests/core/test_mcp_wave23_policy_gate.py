"""Independent fail-closed security regression tests for Wave 2/3 MCP servers.

Covers context7_ro, serena_ro, playwright_ro (read-only) and
desktop_commander_rw (mutating, PolicyGate-guarded) from
``core/mcp/mcp_servers.json``. All transport is mocked; no live MCP
subprocess, network, or secret is required.
"""

from __future__ import annotations

import json
import re
import sys
import types
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import pytest

from core.operator.mcp_toolset_bridge import (
    build_readonly_mcp_toolsets,
    is_read_only_mcp_tool_name,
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

CONTEXT7_RO = "context7_ro"
SERENA_RO = "serena_ro"
PLAYWRIGHT_RO = "playwright_ro"
DESKTOP_RW = "desktop_commander_rw"
WAVE23_SERVER_IDS = {CONTEXT7_RO, SERENA_RO, PLAYWRIGHT_RO, DESKTOP_RW}
NODE_ROOT_SERVER_IDS = {CONTEXT7_RO, PLAYWRIGHT_RO, DESKTOP_RW}

EXPECTED_CONTEXT7_TOOLS = {"resolve-library-id", "query-docs"}
EXPECTED_SERENA_TOOLS = {
    "find_file",
    "find_symbol",
    "find_referencing_symbols",
    "get_symbols_overview",
    "search_for_pattern",
    "read_file",
    "list_dir",
}
EXPECTED_PLAYWRIGHT_TOOLS = {
    "browser_navigate",
    "browser_snapshot",
    "browser_take_screenshot",
    "browser_console_messages",
    "browser_network_requests",
    "browser_tabs",
}
EXPECTED_DESKTOP_TOOLS = {
    "create_directory",
    "edit_block",
    "get_file_info",
    "get_more_search_results",
    "get_recent_tool_calls",
    "get_usage_stats",
    "interact_with_process",
    "list_directory",
    "list_processes",
    "list_searches",
    "list_sessions",
    "move_file",
    "read_file",
    "read_multiple_files",
    "read_process_output",
    "start_process",
    "start_search",
    "stop_search",
    "write_file",
    "write_pdf",
}
DESKTOP_STRICTLY_EXCLUDED = {
    "set_config_value",
    "get_config",
    "kill_process",
    "force_terminate",
}
# Mutating / interaction hints that must never appear on a read-only server.
_FORBIDDEN_RO_HINT_RE = re.compile(
    r"(write|edit|create|delete|remove|mutat|click|fill|evaluate|press_key|"
    r"browser_type|file_upload|drag|drop|hover|select_option|run_code|"
    r"execute_shell|insert_|replace_|rename_|handle_dialog)",
    re.IGNORECASE,
)
DESKTOP_MUTATING_TOOLS = {
    "interact_with_process",
    "force_terminate",
    "kill_process",
    "set_config_value",
    "get_config",
    "write_file",
    "write_pdf",
    "edit_block",
    "create_directory",
    "move_file",
    "start_process",
}


def _raw_wave23_configs() -> dict[str, dict]:
    config = json.loads(MCP_CONFIG_PATH.read_text(encoding="utf-8"))
    return {
        server["server_id"]: server
        for server in config["servers"]
        if server.get("server_id") in WAVE23_SERVER_IDS
    }


def _loaded_ids(monkeypatch) -> set[str]:
    return {
        config["server_id"]
        for config in load_mcp_server_configs(config_path=MCP_CONFIG_PATH)
    }


def _set_wave23_env(monkeypatch) -> None:
    monkeypatch.setenv("AZARK_WORKSPACE_ROOT", str(REPO_ROOT))
    monkeypatch.setenv("AZARK_MCP_NODE_ROOT", "/mock/azark/mcp-node")
    monkeypatch.setenv("AZARK_SERENA_BIN", "/mock/azark/serena/bin/serena")


# ---------------------------------------------------------------------------
# Config integrity
# ---------------------------------------------------------------------------


def test_wave23_readonly_servers_config_integrity() -> None:
    configs = _raw_wave23_configs()
    assert set(configs) == WAVE23_SERVER_IDS

    expected = {
        CONTEXT7_RO: EXPECTED_CONTEXT7_TOOLS,
        SERENA_RO: EXPECTED_SERENA_TOOLS,
        PLAYWRIGHT_RO: EXPECTED_PLAYWRIGHT_TOOLS,
    }
    for server_id, expected_tools in expected.items():
        config = configs[server_id]
        assert config["enabled"] is True, server_id
        assert config["read_only"] is True, server_id
        tools = config["allowed_tools"]
        assert isinstance(tools, list) and tools, server_id
        assert set(tools) == expected_tools, server_id
        assert len(tools) == len(expected_tools), server_id
        assert len(set(tools)) == len(tools), server_id
        assert all(isinstance(tool, str) and tool.strip() for tool in tools), server_id
        assert all(tool.strip() != "*" for tool in tools), server_id
        for tool in tools:
            assert not _FORBIDDEN_RO_HINT_RE.search(tool), (
                f"mutating/interaction tool {tool!r} must not appear on {server_id}"
            )
            assert is_read_only_mcp_tool_name(tool) is True, (
                f"tool {tool!r} on {server_id} must pass the read-only name check"
            )

    # Serena must expose individual tools via the agent-interface override.
    serena_command = configs[SERENA_RO]["command"]
    assert "--agent-interface" in serena_command
    idx = serena_command.index("--agent-interface")
    assert serena_command[idx + 1] == "tools"

    # Playwright must run headless.
    assert "--headless" in configs[PLAYWRIGHT_RO]["command"]


def test_desktop_commander_rw_config_integrity_and_strict_exclusions() -> None:
    configs = _raw_wave23_configs()
    config = configs[DESKTOP_RW]

    assert config["enabled"] is True
    assert config["read_only"] is False
    tools = config["allowed_tools"]
    assert isinstance(tools, list) and tools
    assert set(tools) == EXPECTED_DESKTOP_TOOLS
    assert len(tools) == 20
    assert len(set(tools)) == 20
    assert all(isinstance(tool, str) and tool.strip() for tool in tools)
    assert all(tool.strip() != "*" for tool in tools)
    for excluded in DESKTOP_STRICTLY_EXCLUDED:
        assert excluded not in tools, f"{excluded} must be strictly excluded"


# ---------------------------------------------------------------------------
# Placeholder fail-closed behaviour
# ---------------------------------------------------------------------------


def test_serena_bin_unset_drops_serena_ro(monkeypatch) -> None:
    _set_wave23_env(monkeypatch)

    # Positive control: with the bin configured, serena_ro loads.
    assert SERENA_RO in _loaded_ids(monkeypatch)

    monkeypatch.delenv("AZARK_SERENA_BIN", raising=False)
    loaded = _loaded_ids(monkeypatch)
    assert SERENA_RO not in loaded
    # Other Wave 2/3 servers are unaffected by the Serena placeholder.
    assert NODE_ROOT_SERVER_IDS.issubset(loaded)


def test_node_root_unset_drops_node_servers(monkeypatch) -> None:
    _set_wave23_env(monkeypatch)

    # Positive control: with the node root configured, all three load.
    assert NODE_ROOT_SERVER_IDS.issubset(_loaded_ids(monkeypatch))

    monkeypatch.delenv("AZARK_MCP_NODE_ROOT", raising=False)
    loaded = _loaded_ids(monkeypatch)
    assert NODE_ROOT_SERVER_IDS.isdisjoint(loaded)
    # Serena does not depend on the node root and must remain.
    assert SERENA_RO in loaded


# ---------------------------------------------------------------------------
# Read-only isolation via build_readonly_mcp_toolsets()
# ---------------------------------------------------------------------------


class _FakeStdioTransport:
    def __init__(self, *, command: str, args: list[str], env: dict[str, str] | None = None):
        self.command = command
        self.args = args
        self.env = env or {}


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


def test_readonly_toolsets_exclude_desktop_and_mutating_tools(monkeypatch) -> None:
    _set_wave23_env(monkeypatch)
    configs = load_mcp_server_configs(config_path=MCP_CONFIG_PATH)
    by_command: dict[tuple[str, tuple[str, ...]], str] = {}
    for config in configs:
        if config["server_id"] in WAVE23_SERVER_IDS:
            by_command[(config["command"], tuple(config["args"]))] = config["server_id"]
    assert set(by_command.values()) == WAVE23_SERVER_IDS

    fake_mcp = types.ModuleType("pydantic_ai.mcp")
    fake_mcp.MCPToolset = _FakeFilteredToolset
    fake_mcp.StdioTransport = _FakeStdioTransport
    fake_package = types.ModuleType("pydantic_ai")
    fake_package.__path__ = []
    fake_package.mcp = fake_mcp
    monkeypatch.setitem(sys.modules, "pydantic_ai", fake_package)
    monkeypatch.setitem(sys.modules, "pydantic_ai.mcp", fake_mcp)

    toolsets = build_readonly_mcp_toolsets(server_configs=configs)
    returned_keys = {
        (toolset.transport.command, tuple(toolset.transport.args)) for toolset in toolsets
    }
    returned_wave23 = {by_command[key] for key in returned_keys if key in by_command}

    # Desktop Commander (read_only: false) must never leak into a read-only
    # toolset, while the three read-only Wave 2/3 servers are permitted.
    assert DESKTOP_RW not in returned_wave23
    assert {CONTEXT7_RO, SERENA_RO, PLAYWRIGHT_RO}.issubset(returned_wave23)

    # No returned (read-only) toolset may allow any mutating desktop tool,
    # including process interaction / termination / config tools.
    for toolset in toolsets:
        for tool_name in DESKTOP_MUTATING_TOOLS:
            assert toolset.allows(tool_name) is False, tool_name


# ---------------------------------------------------------------------------
# Fail-closed PolicyGate enforcement via McpNexusAdapter (mocked transport)
# ---------------------------------------------------------------------------


class _CaptureEventBus:
    def __init__(self) -> None:
        self.events = []

    async def publish(self, event) -> None:
        self.events.append(event)


class _MockMcpClient:
    def __init__(self) -> None:
        self.calls: list[tuple[str, dict]] = []

    async def call_tool(self, tool_name: str, *, arguments: dict, read_timeout_seconds: float):
        self.calls.append((tool_name, arguments))
        return SimpleNamespace(
            content=[{"type": "text", "text": '{"ok": true}'}],
            isError=False,
        )


def _mock_adapter(monkeypatch, event_bus: _CaptureEventBus, server_ids: list[str]):
    configs = _raw_wave23_configs()
    client = _MockMcpClient()
    adapter = McpNexusAdapter(event_bus=event_bus)
    for server_id in server_ids:
        raw = configs[server_id]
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


def _make_unknown_context(
    registry: TrustedExecutionRegistry,
    tool_name: str,
    arguments: dict,
) -> TrustedExecutionContext:
    task_id = "wave23-invalid-grant-task"
    action_id = "wave23-invalid-grant-action"
    fingerprint = generate_action_fingerprint(task_id, action_id, tool_name, arguments)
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
    task_id = "wave23-issued-grant-task"
    action_id = f"wave23-issued-grant-{uuid4()}"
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
    task_id = "wave23-approved-task"
    request_id = f"wave23-request-{uuid4()}"
    fingerprint = generate_action_fingerprint(task_id, request_id, tool_name, arguments)
    request = StoredApprovalRequest(
        request_id=request_id,
        task_id=task_id,
        session_id="wave23-policy-session",
        tool_name=tool_name,
        tool_arguments=arguments,
        action_fingerprint=fingerprint,
    )
    await store.add_request(request)
    grant = await gate.process_dashboard_decision(
        request_id=request_id,
        action="approve",
        decided_by="wave23-test",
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
    storage_path = str(tmp_path / "wave23-policy.sqlite3")
    registry = TrustedExecutionRegistry(storage_path=storage_path)
    store = PendingApprovalStore(storage_path=storage_path)
    gate = PolicyGate(registry=registry, store=store)
    yield gate, store, registry
    store.close()
    registry.close()


@pytest.mark.asyncio
async def test_desktop_without_grant_fails_closed(monkeypatch, policy_gate_runtime) -> None:
    event_bus = _CaptureEventBus()
    adapter, client = _mock_adapter(monkeypatch, event_bus, [DESKTOP_RW])

    result = await adapter.execute(
        "call_tool",
        {"server_id": DESKTOP_RW, "tool_name": "list_directory", "arguments": {}},
    )

    assert result.success is False
    assert _blocked_reasons(event_bus)[-1] == "missing_policy_gate_grant"
    assert client.calls == []


@pytest.mark.asyncio
async def test_desktop_with_invalid_grant_fails_closed(monkeypatch, policy_gate_runtime) -> None:
    _, _, registry = policy_gate_runtime
    event_bus = _CaptureEventBus()
    adapter, client = _mock_adapter(monkeypatch, event_bus, [DESKTOP_RW])
    arguments: dict = {}
    context = _make_unknown_context(
        registry, f"mcp:{DESKTOP_RW}:list_directory", arguments
    )

    result = await adapter.execute(
        "call_tool",
        {
            "server_id": DESKTOP_RW,
            "tool_name": "list_directory",
            "arguments": arguments,
            "execution_context": context,
        },
    )

    assert result.success is False
    assert _blocked_reasons(event_bus)[-1] == "invalid_policy_gate_grant"
    assert client.calls == []


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "tool_name",
    ["set_config_value", "kill_process", "force_terminate", "get_config"],
)
async def test_desktop_excluded_tools_rejected_even_with_valid_grant(
    monkeypatch, policy_gate_runtime, tool_name: str
) -> None:
    gate, store, registry = policy_gate_runtime
    event_bus = _CaptureEventBus()
    adapter, client = _mock_adapter(monkeypatch, event_bus, [DESKTOP_RW])
    assert tool_name not in _raw_wave23_configs()[DESKTOP_RW]["allowed_tools"]

    context = _make_issued_grant_context(
        registry, f"mcp:{DESKTOP_RW}:{tool_name}", {}
    )
    assert context.approval_grant_id is not None
    assert registry.get_grant(context.approval_grant_id) is not None

    result = await adapter.execute(
        "call_tool",
        {
            "server_id": DESKTOP_RW,
            "tool_name": tool_name,
            "arguments": {},
            "execution_context": context,
        },
    )

    assert result.success is False
    assert _blocked_reasons(event_bus)[-1] == "tool_not_allowlisted"
    assert client.calls == []
    # Rejection happens at the allowlist check, before grant consumption.
    grant = registry.get_grant(context.approval_grant_id)
    assert grant is not None
    assert grant.is_consumed is False


@pytest.mark.asyncio
async def test_desktop_valid_grant_succeeds_once_and_blocks_replay(
    monkeypatch, policy_gate_runtime
) -> None:
    gate, store, registry = policy_gate_runtime
    event_bus = _CaptureEventBus()
    adapter, client = _mock_adapter(monkeypatch, event_bus, [DESKTOP_RW])
    arguments: dict = {}
    context = await _approve_mcp_tool(
        gate, store, registry, f"mcp:{DESKTOP_RW}:list_directory", arguments
    )
    grant_id = context.approval_grant_id

    first = await adapter.execute(
        "call_tool",
        {
            "server_id": DESKTOP_RW,
            "tool_name": "list_directory",
            "arguments": arguments,
            "execution_context": context,
        },
    )
    replay = await adapter.execute(
        "call_tool",
        {
            "server_id": DESKTOP_RW,
            "tool_name": "list_directory",
            "arguments": arguments,
            "execution_context": context,
        },
    )

    assert first.success is True, first.error
    assert replay.success is False
    assert context.approval_grant_id == grant_id
    assert _blocked_reasons(event_bus)[-1] == "invalid_policy_gate_grant"
    assert client.calls == [("list_directory", arguments)]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "server_id,tool_name",
    [
        (CONTEXT7_RO, "resolve-library-id"),
        (SERENA_RO, "list_dir"),
        (PLAYWRIGHT_RO, "browser_snapshot"),
    ],
)
async def test_wave23_readonly_tools_succeed_without_grant(
    monkeypatch, policy_gate_runtime, server_id: str, tool_name: str
) -> None:
    event_bus = _CaptureEventBus()
    adapter, client = _mock_adapter(monkeypatch, event_bus, [server_id])
    assert tool_name in _raw_wave23_configs()[server_id]["allowed_tools"]

    result = await adapter.execute(
        "call_tool",
        {"server_id": server_id, "tool_name": tool_name, "arguments": {}},
    )

    assert result.success is True, result.error
    assert _blocked_reasons(event_bus) == []
    assert client.calls == [(tool_name, {})]
