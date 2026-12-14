from __future__ import annotations

import json
from types import SimpleNamespace
import pytest

from core.mcp.code_intelligence_mcp import (
    AST_GREP_RO_TOOLS,
    CODEBASE_MEMORY_EXCLUDED_TOOLS,
    CODEBASE_MEMORY_RO_TOOLS,
    build_ast_grep_mcp_registration,
    build_codebase_memory_mcp_registration,
    register_code_intelligence_mcps,
    register_declarative_mcps,
)
from nexus.application.gateway import NexusAdapterCatalog
from nexus.infrastructure.adapters.mcp_adapter import McpNexusAdapter


def test_code_intelligence_specs_enforce_read_only_and_allowlists():
    cbm_spec = build_codebase_memory_mcp_registration()
    sg_spec = build_ast_grep_mcp_registration()
    if cbm_spec is None and sg_spec is None:
        pytest.skip("No local code-intelligence MCP binaries installed on this host.")

    adapter = McpNexusAdapter()
    if cbm_spec is not None:
        assert cbm_spec.server_id == "codebase_memory_ro"
        assert cbm_spec.read_only is True
        assert cbm_spec.protocol_mode == "auto"
        assert set(cbm_spec.allowed_tools) == set(CODEBASE_MEMORY_RO_TOOLS)
        assert CODEBASE_MEMORY_EXCLUDED_TOOLS.isdisjoint(set(cbm_spec.allowed_tools))
        adapter.register_server(cbm_spec)

    if sg_spec is not None:
        assert sg_spec.server_id == "ast_grep_ro"
        assert sg_spec.read_only is True
        assert sg_spec.protocol_mode == "auto"
        assert sg_spec.extra_env.get("AST_GREP_PATH")
        assert set(sg_spec.allowed_tools) == set(AST_GREP_RO_TOOLS)
        adapter.register_server(sg_spec)
        env = adapter._build_stdio_env(sg_spec)
        assert env["AST_GREP_PATH"] == sg_spec.extra_env["AST_GREP_PATH"]


def test_declarative_mcp_registry_loads_json_config(tmp_path):
    cfg = tmp_path / "mcp_servers.json"
    cfg.write_text(
        json.dumps(
            {
                "servers": [
                    {
                        "server_id": "custom_tool_ro",
                        "transport": "stdio",
                        "command": ["/bin/echo", "ok"],
                        "cwd": "${AZARK_WORKSPACE_ROOT}",
                        "allowed_tools": ["ping"],
                        "read_only": True,
                        "enabled": True,
                    }
                ]
            }
        ),
        encoding="utf-8",
    )
    adapter = McpNexusAdapter()
    loaded = register_declarative_mcps(adapter, config_path=str(cfg), workspace_root=str(tmp_path))
    assert loaded == ["custom_tool_ro"]
    assert "custom_tool_ro" in adapter._servers
    assert adapter._servers["custom_tool_ro"].cwd == str(tmp_path.resolve())


@pytest.mark.asyncio
async def test_live_code_intelligence_servers_via_real_catalog_and_mcp_router():
    """100% real end-to-end test: real NexusAdapterCatalog + real McpNexusAdapter + real STDIO servers."""
    from api.v1.mcp_router import (
        AuthPrincipal,
        Role,
        _all_mcp_tool_definitions,
        _execute_mcp_tool,
        invalidate_bridged_mcp_cache,
    )

    invalidate_bridged_mcp_cache()

    adapter = McpNexusAdapter()
    registered = register_code_intelligence_mcps(adapter)
    if not registered:
        pytest.skip("No local code-intelligence MCP binaries installed on this host.")

    catalog = NexusAdapterCatalog()
    catalog.register(adapter)
    real_nexus = SimpleNamespace(adapter_catalog=catalog, event_bus=None)

    defs = await _all_mcp_tool_definitions(real_nexus)
    names = {d["name"] for d in defs}

    if "ast_grep_ro" in registered:
        assert "ast_grep__find_code" in names
        assert "ast_grep__dump_syntax_tree" in names
        res = await _execute_mcp_tool(nexus=real_nexus, principal=AuthPrincipal(role=Role.OPERATOR, actor="azark-operator", credential_source="azark-operator"), tool_name="ast_grep__dump_syntax_tree", arguments={"code": "def hello(x): return x + 1", "language": "python", "format": "cst"}, session_id="live-real-test")
        assert res.get("isError") is False

    if "codebase_memory_ro" in registered:
        assert "codebase_memory__list_projects" in names
        assert "codebase_memory__search_graph" in names
        assert "codebase_memory__delete_project" not in names
        res = await _execute_mcp_tool(nexus=real_nexus, principal=AuthPrincipal(role=Role.OPERATOR, actor="azark-operator", credential_source="azark-operator"), tool_name="codebase_memory__list_projects", arguments={}, session_id="live-real-test")
        assert res.get("isError") is False

    invalidate_bridged_mcp_cache()


def test_reload_declarative_mcps_adds_updates_and_removes_without_touching_builtins(tmp_path):
    from core.mcp.code_intelligence_mcp import reload_declarative_mcps
    from core.mcp.cli import main as cli_main

    cfg = tmp_path / "mcp_servers.json"
    adapter = McpNexusAdapter()
    # Register a built-in server first
    cbm = build_codebase_memory_mcp_registration()
    if cbm is not None:
        adapter.register_server(cbm)

    assert cli_main([
        "--config", str(cfg),
        "add", "rapid_srv_1",
        "--cmd", "/bin/echo",
        "--args", "hello",
        "--allow", "ping", "status",
    ]) == 0

    s1 = reload_declarative_mcps(adapter, config_path=str(cfg), workspace_root=str(tmp_path))
    assert s1["added"] == ["rapid_srv_1"]
    assert s1["removed"] == []
    assert "rapid_srv_1" in adapter._servers

    assert cli_main(["--config", str(cfg), "remove", "rapid_srv_1"]) == 0
    s2 = reload_declarative_mcps(adapter, config_path=str(cfg), workspace_root=str(tmp_path))
    assert s2["removed"] == ["rapid_srv_1"]
    assert "rapid_srv_1" not in adapter._servers
    if cbm is not None:
        assert "codebase_memory_ro" in adapter._servers


@pytest.mark.asyncio
async def test_mcp_servers_list_and_reload_endpoints_roundtrip(tmp_path, monkeypatch):
    from api.v1.mcp_router import (
        AuthPrincipal,
        Role,
        list_registered_mcp_servers,
        reload_declarative_mcp_servers,
    )

    cfg = tmp_path / "mcp_servers.json"
    cfg.write_text(
        json.dumps(
            {
                "servers": [
                    {
                        "server_id": "hot_plugin_ro",
                        "transport": "stdio",
                        "command": ["/bin/echo", "ok"],
                        "allowed_tools": ["health"],
                        "read_only": True,
                        "enabled": True,
                    }
                ]
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setenv("AZARK_MCP_SERVERS_CONFIG", str(cfg))

    adapter = McpNexusAdapter()
    catalog = NexusAdapterCatalog()
    catalog.register(adapter)
    nexus = SimpleNamespace(
        adapter_catalog=catalog,
        event_bus=None,
        runtime_adapter=SimpleNamespace(workspace_root=str(tmp_path)),
    )
    req = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(nexus=nexus)))

    admin_role = getattr(Role, "ADMIN", Role.OPERATOR)
    admin_principal = AuthPrincipal(role=admin_role, actor="azark-admin", credential_source="azark-admin")
    op_principal = AuthPrincipal(role=Role.OPERATOR, actor="azark-operator", credential_source="azark-operator")

    rel = await reload_declarative_mcp_servers(req, principal=admin_principal)
    assert rel["status"] == "reloaded"
    assert rel["summary"]["added"] == ["hot_plugin_ro"]

    listed = await list_registered_mcp_servers(req, principal=op_principal)
    ids = {s["server_id"] for s in listed["servers"]}
    assert "hot_plugin_ro" in ids
