import pytest
from nexus.infrastructure.adapters.base import AdapterHealthState, NexusAdapterCatalog
from nexus.infrastructure.adapters.kiwix_adapter import KiwixNexusAdapter
from nexus.infrastructure.adapters.mcp_adapter import McpNexusAdapter, McpServerRegistration
from nexus.infrastructure.adapters.opencode_acp_adapter import OpenCodeNexusAdapter
from nexus.infrastructure.adapters.playwright_browser_adapter import PlaywrightBrowserAdapter


@pytest.mark.asyncio
async def test_mcp_adapter_enforces_allowlist_and_policy_gate():
    async def _fake_transport(server_id: str, tool_name: str, args: dict):
        return {"echo": tool_name, "args": args}

    mcp = McpNexusAdapter(transport_handler=_fake_transport)
    mcp.register_server(
        McpServerRegistration(
            server_id="code-graph-mcp",
            endpoint_or_cmd="npx codebase-memory-mcp",
            allowed_tools=["find_callers"],
            read_only=True,
        )
    )
    mcp.register_server(
        McpServerRegistration(
            server_id="fs-writer-mcp",
            endpoint_or_cmd="npx fs-mcp",
            allowed_tools=["write_doc"],
            read_only=False,
        )
    )

    # Read-only allowlisted tool succeeds
    ok = await mcp.execute(
        "call_tool",
        {"server_id": "code-graph-mcp", "tool_name": "find_callers", "arguments": {"symbol": "PolicyGate"}},
    )
    assert ok.success is True
    assert ok.output["result"]["echo"] == "find_callers"

    # Unlisted tool rejected fail-closed
    blocked_tool = await mcp.execute(
        "call_tool",
        {"server_id": "code-graph-mcp", "tool_name": "drop_db", "arguments": {}},
    )
    assert blocked_tool.success is False
    assert "not allowlisted" in (blocked_tool.error or "")

    # Mutating MCP server blocked without PolicyGate approval
    blocked_mut = await mcp.execute(
        "call_tool",
        {"server_id": "fs-writer-mcp", "tool_name": "write_doc", "arguments": {}},
    )
    assert blocked_mut.success is False
    assert "policy gate" in (blocked_mut.error or "").lower()


@pytest.mark.asyncio
async def test_playwright_browser_adapter_gates_sensitive_actions():
    browser = PlaywrightBrowserAdapter(headless=True)
    res = await browser.execute("submit_form", {"url": "https://example.com"})
    assert res.success is False
    assert "PolicyGate" in (res.error or "")


@pytest.mark.asyncio
async def test_nexus_adapter_catalog_collects_truthful_health_matrix():
    catalog = NexusAdapterCatalog()
    catalog.register(KiwixNexusAdapter())
    catalog.register(McpNexusAdapter())
    catalog.register(PlaywrightBrowserAdapter())
    catalog.register(OpenCodeNexusAdapter())

    matrix = await catalog.get_health_matrix()
    assert len(matrix) == 4
    ids = {item["adapter_id"] for item in matrix}
    assert ids == {"kiwix_tools", "mcp_protocol", "playwright_browser", "opencode_acp"}
    mcp_row = next(item for item in matrix if item["adapter_id"] == "mcp_protocol")
    assert mcp_row["status"] == AdapterHealthState.READY.value
