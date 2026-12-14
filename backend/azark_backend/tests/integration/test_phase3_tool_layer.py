"""
Phase 3 Unified Tool Adapter Layer & Offline Knowledge Regression Suite:
Verifies all 5 acceptance criteria from Section 8 (Phase 3) of the Roadmap:
1. Every tool declares input/output schemas, risk, permissions, timeout, resource limits,
   locality/offline status, and audit behavior.
2. Unknown tool names and malformed arguments are rejected.
3. MCP servers cannot bypass the same PolicyGate and audit path.
4. Browser operations requiring login, submission, publishing, or irreversible effects require approval.
5. Local knowledge remains searchable with internet disconnected.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from core.security.execution_context import (
    ApprovalSource,
    TrustedExecutionContext,
    TrustedExecutionRegistry,
    generate_action_fingerprint,
)
from core.tools.base import BaseTool
from core.tools.bounded_diagnostic_tools import KiwixSearchTool
from core.tools.registry import ToolRegistry
from core.tools.schemas import RiskLevel, ToolContract, ToolResult
from nexus.infrastructure.adapters.kiwix_adapter import KiwixNexusAdapter
from nexus.infrastructure.adapters.mcp_adapter import McpNexusAdapter, McpServerRegistration
from nexus.infrastructure.adapters.playwright_browser_adapter import PlaywrightBrowserAdapter


class _TypedLocalTool(BaseTool):
    """Test tool declaring complete Phase 3 ToolContract metadata and strict JSON Schema."""

    @property
    def name(self) -> str:
        return "typed_local_query"

    @property
    def contract(self) -> ToolContract:
        return ToolContract(
            name=self.name,
            description="Deterministic offline query tool with strict schema.",
            input_schema={
                "type": "object",
                "required": ["query", "limit"],
                "properties": {
                    "query": {"type": "string"},
                    "limit": {"type": "integer"},
                    "mode": {"type": "string", "enum": ["fast", "exact"]},
                },
                "additionalProperties": False,
            },
            output_schema={"type": "object"},
            risk_level=RiskLevel.LOW,
            requires_human_approval=False,
            permissions=["knowledge:read"],
            timeout_seconds=10.0,
            resource_limits={"max_memory_mb": 128, "max_output_bytes": 16384},
            locality="local_offline",
            offline_capable=True,
            audit_behavior="ledger_all",
        )

    def _run(self, **kwargs) -> ToolResult:
        return ToolResult(
            success=True,
            data={"query": kwargs["query"], "limit": kwargs["limit"]},
            evidence="TYPED_LOCAL_OK",
        )


def test_p3_criterion_1_every_tool_declares_complete_contract_metadata():
    registry = ToolRegistry()
    registry.register(_TypedLocalTool())
    registry.register(KiwixSearchTool())

    contracts = registry.get_all_contracts()
    assert len(contracts) == 2

    for c in contracts:
        assert isinstance(c.input_schema, dict)
        assert isinstance(c.output_schema, dict)
        assert isinstance(c.risk_level, RiskLevel)
        assert isinstance(c.permissions, list)
        assert c.timeout_seconds > 0
        assert isinstance(c.resource_limits, dict)
        assert c.locality in ("local_offline", "local_network", "external_network")
        assert isinstance(c.offline_capable, bool)
        assert c.audit_behavior in ("ledger_all", "ledger_mutations", "none")


def test_p3_criterion_2_unknown_tools_and_malformed_arguments_rejected():
    registry = ToolRegistry()
    registry.register(_TypedLocalTool())

    unknown_res = registry.execute_tool("non_existent_tool_xyz", query="hello")
    assert unknown_res.success is False
    assert unknown_res.evidence == "UNKNOWN_TOOL_REJECTED"

    missing_res = registry.execute_tool("typed_local_query", query="hello")
    assert missing_res.success is False
    assert missing_res.evidence == "SCHEMA_VALIDATION_FAILED"
    assert "limit" in (missing_res.error_message or "")

    wrong_type_res = registry.execute_tool("typed_local_query", query="hello", limit=True)
    assert wrong_type_res.success is False
    assert wrong_type_res.evidence == "SCHEMA_VALIDATION_FAILED"

    extra_prop_res = registry.execute_tool(
        "typed_local_query",
        query="hello",
        limit=5,
        injected_extra="bad",
    )
    assert extra_prop_res.success is False
    assert extra_prop_res.evidence == "SCHEMA_VALIDATION_FAILED"

    valid_res = registry.execute_tool("typed_local_query", query="hello", limit=5, mode="fast")
    assert valid_res.success is True
    assert valid_res.data == {"query": "hello", "limit": 5}


@pytest.mark.asyncio
async def test_p3_criterion_3_mcp_servers_cannot_bypass_policy_gate_and_audit():
    called = {"count": 0}

    async def fake_mcp_transport(server_id: str, tool_name: str, args: dict) -> dict:
        called["count"] += 1
        return {"written": True, "args": args}

    mcp = McpNexusAdapter(transport_handler=fake_mcp_transport)
    mcp.register_server(
        McpServerRegistration(
            server_id="local_git_mcp",
            transport="stdio",
            endpoint_or_cmd="mcp-git",
            allowed_tools=["commit_changes"],
            tool_schemas={
                "commit_changes": {
                    "type": "object",
                    "required": ["message"],
                    "properties": {"message": {"type": "string"}},
                    "additionalProperties": False,
                }
            },
            read_only=False,
            enabled=True,
        )
    )

    spoof_res = await mcp.execute(
        "call_tool",
        {
            "server_id": "local_git_mcp",
            "tool_name": "commit_changes",
            "arguments": {"message": "feat: test"},
            "policy_gate_approved": True,
        },
    )
    assert spoof_res.success is False
    assert "SECURITY POLICY GATE" in (spoof_res.error or "")
    assert called["count"] == 0
    assert mcp.audit_log[-1]["decision"] == "POLICY_GATE_BLOCKED"

    bad_args_res = await mcp.execute(
        "call_tool",
        {
            "server_id": "local_git_mcp",
            "tool_name": "commit_changes",
            "arguments": {"message": 12345},
        },
    )
    assert bad_args_res.success is False
    assert "schema validation failed" in (bad_args_res.error or "").lower()

    sec_reg = TrustedExecutionRegistry()
    args = {"message": "feat: authorized commit"}
    fp = generate_action_fingerprint("task-mcp-1", "act-1", "mcp:local_git_mcp:commit_changes", args)
    grant = sec_reg.issue_grant(
        tool_name="mcp:local_git_mcp:commit_changes",
        task_id="task-mcp-1",
        action_id="act-1",
        fingerprint=fp,
        source=ApprovalSource.DASHBOARD_CONFIRMATION,
    )
    ctx = TrustedExecutionContext(
        task_id="task-mcp-1",
        action_id="act-1",
        tool_name="mcp:local_git_mcp:commit_changes",
        action_fingerprint=fp,
        approval_grant_id=grant.grant_id,
        registry=sec_reg,
    )

    ok_res = await mcp.execute(
        "call_tool",
        {
            "server_id": "local_git_mcp",
            "tool_name": "commit_changes",
            "arguments": args,
            "execution_context": ctx,
        },
    )
    assert ok_res.success is True
    assert called["count"] == 1
    assert grant.is_consumed is True
    assert mcp.audit_log[-1]["decision"] == "EXECUTED"


@pytest.mark.asyncio
async def test_p3_criterion_4_browser_sensitive_actions_require_policy_gate_approval():
    browser = PlaywrightBrowserAdapter(headless=True)
    browser.playwright_installed = False
    browser.browser_binary = None

    for gated_action in ("login", "submit_form", "publish", "purchase", "delete"):
        blocked = await browser.execute(
            gated_action,
            {"url": "http://127.0.0.1:8080/form", "policy_gate_approved": True},
        )
        assert blocked.success is False
        assert "SECURITY POLICY GATE" in (blocked.error or "")

    sec_reg = TrustedExecutionRegistry()
    params = {"url": "http://127.0.0.1:8080/login"}
    fp = generate_action_fingerprint("task-web-1", "act-1", "browser:login", params)
    grant = sec_reg.issue_grant(
        tool_name="browser:login",
        task_id="task-web-1",
        action_id="act-1",
        fingerprint=fp,
        source=ApprovalSource.DASHBOARD_CONFIRMATION,
    )
    ctx = TrustedExecutionContext(
        task_id="task-web-1",
        action_id="act-1",
        tool_name="browser:login",
        action_fingerprint=fp,
        approval_grant_id=grant.grant_id,
        registry=sec_reg,
    )

    approved_attempt = await browser.execute(
        "login",
        {"url": "http://127.0.0.1:8080/login", "execution_context": ctx},
    )
    assert grant.is_consumed is True
    assert "SECURITY POLICY GATE" not in (approved_attempt.error or "")
    assert browser.audit_log[-1]["decision"] == "POLICY_GATE_APPROVED"


@pytest.mark.asyncio
async def test_p3_criterion_5_local_knowledge_searchable_offline(tmp_path: Path):
    zim_dir = tmp_path / "kiwix_zim"
    zim_dir.mkdir(parents=True, exist_ok=True)
    (zim_dir / "python_docs_en_maxi_2026-01.zim").write_bytes(b"ZIM\x04offline_archive_header")

    kiwix = KiwixNexusAdapter(zim_dir=zim_dir)
    health = await kiwix.health_check()
    assert health.status.value == "READY"
    assert health.execution_mode == "live"

    search_res = await kiwix.execute("search", {"query": "asyncio", "limit": 3})
    assert search_res.success is True
    assert isinstance(search_res.output, dict)
