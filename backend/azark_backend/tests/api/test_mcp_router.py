"""
Tests for AZARK AIOS Native Streamable HTTP MCP Bridge (/api/v1/mcp).
Verifies Bearer RBAC, JSON-RPC 2.0 initialize/tools/list/tools/call, Kiwix lookup,
memory resolution, and fail-closed PolicyGate enforcement on run_host_pytest.
"""

from __future__ import annotations

# Credential-shaped values in this test module are DUMMY/TEST fixtures only.

import os
from unittest.mock import AsyncMock, MagicMock

import pytest
from httpx import ASGITransport, AsyncClient

os.environ.setdefault("AZARK_VIEWER_KEY", "test-viewer-key-2026")
os.environ.setdefault("AZARK_API_KEY", "test-operator-key-2026")  # DUMMY/TEST fixture
os.environ.setdefault("AZARK_ADMIN_KEY", "test-admin-key-2026")

from api.server import app
from core.tools.schemas import ToolResult
from nexus.application.gateway import NexusGateway

VIEWER_HEADERS = {"Authorization": f"Bearer {os.environ['AZARK_VIEWER_KEY']}"}
OPERATOR_HEADERS = {"Authorization": f"Bearer {os.environ['AZARK_API_KEY']}"}


@pytest.fixture(autouse=True)
def _ensure_nexus():
    if not hasattr(app.state, "nexus") or app.state.nexus is None:
        app.state.nexus = NexusGateway()
        app.state.active_components = ["NexusGateway", "AirLLMProvider"]
    yield


@pytest.mark.asyncio
async def test_mcp_rbac_and_initialize_and_tools_list():
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        # Unauthenticated -> 401; Viewer -> 403
        assert (await client.post("/api/v1/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "ping"})).status_code == 401
        assert (
            await client.post("/api/v1/mcp", headers=VIEWER_HEADERS, json={"jsonrpc": "2.0", "id": 1, "method": "ping"})
        ).status_code == 403

        # Initialize handshake mints Mcp-Session-Id
        init_resp = await client.post(
            "/api/v1/mcp",
            headers=OPERATOR_HEADERS,
            json={
                "jsonrpc": "2.0",
                "id": 1,
                "method": "initialize",
                "params": {"protocolVersion": "2025-11-25", "capabilities": {}, "clientInfo": {"name": "test"}},
            },
        )
        assert init_resp.status_code == 200, init_resp.text
        sid = init_resp.headers.get("mcp-session-id")
        assert sid
        body = init_resp.json()
        assert body["result"]["protocolVersion"] == "2025-11-25"
        assert "tools" in body["result"]["capabilities"]

        # Notification returns 202
        notif = await client.post(
            "/api/v1/mcp",
            headers={**OPERATOR_HEADERS, "Mcp-Session-Id": sid},
            json={"jsonrpc": "2.0", "method": "notifications/initialized"},
        )
        assert notif.status_code == 202

        # tools/list exposes native AZARK tools
        list_resp = await client.post(
            "/api/v1/mcp",
            headers={**OPERATOR_HEADERS, "Mcp-Session-Id": sid},
            json={"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}},
        )
        assert list_resp.status_code == 200
        names = {t["name"] for t in list_resp.json()["result"]["tools"]}
        assert {
            "system_health",
            "kiwix_search",
            "memory_resolve_context",
            "memory_promote",
            "operator_tasks_status",
            "policy_gate_pending",
            "run_host_pytest",
        }.issubset(names)

        # DELETE closes session cleanly
        del_resp = await client.delete("/api/v1/mcp", headers={**OPERATOR_HEADERS, "Mcp-Session-Id": sid})
        assert del_resp.status_code == 204


@pytest.mark.asyncio
async def test_mcp_kiwix_search_and_operator_status(monkeypatch):
    orig_exec = app.state.nexus.tool_registry.execute_tool

    def _mock_exec(name, **kwargs):
        if name == "kiwix_search":
            return ToolResult(
                success=True,
                data={"query": kwargs["query"], "matches": [{"archive": "fastapi.zim", "title": "APIRouter"}]},
                evidence="mock kiwix match",
            )
        return orig_exec(name, **kwargs)

    monkeypatch.setattr(app.state.nexus.tool_registry, "execute_tool", _mock_exec)

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        resp = await client.post(
            "/api/v1/mcp",
            headers=OPERATOR_HEADERS,
            json={
                "jsonrpc": "2.0",
                "id": 10,
                "method": "tools/call",
                "params": {"name": "kiwix_search", "arguments": {"query": "APIRouter", "archive_filter": "fastapi"}},
            },
        )
        assert resp.status_code == 200
        res = resp.json()["result"]
        assert res["isError"] is False
        assert res["structuredContent"]["matches"][0]["title"] == "APIRouter"

        stat_resp = await client.post(
            "/api/v1/mcp",
            headers=OPERATOR_HEADERS,
            json={
                "jsonrpc": "2.0",
                "id": 11,
                "method": "tools/call",
                "params": {"name": "operator_tasks_status", "arguments": {"limit": 5}},
            },
        )
        assert stat_resp.status_code == 200
        assert stat_resp.json()["result"]["isError"] is False


@pytest.mark.asyncio
async def test_mcp_run_host_pytest_enforces_fail_closed_policy_gate(monkeypatch):
    orig_exec = app.state.nexus.tool_registry.execute_tool

    def _mock_pytest(name, **kwargs):
        if name == "bounded_pytest_run":
            ctx = kwargs.get("execution_context")
            assert ctx is not None
            ok, err = ctx.verify_authorization("bounded_pytest_run", {"target_path": kwargs["target_path"]})
            assert ok, err
            return ToolResult(
                success=True,
                data={"exit_code": 0, "passed": True, "target": kwargs["target_path"]},
                evidence="pytest verified",
            )
        return orig_exec(name, **kwargs)

    monkeypatch.setattr(app.state.nexus.tool_registry, "execute_tool", _mock_pytest)

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        # 1. Without approval -> MUST fail closed and queue a PolicyGate request
        blocked = await client.post(
            "/api/v1/mcp",
            headers=OPERATOR_HEADERS,
            json={
                "jsonrpc": "2.0",
                "id": 20,
                "method": "tools/call",
                "params": {
                    "name": "run_host_pytest",
                    "arguments": {"target_path": "tests/api/test_openai_compat_router.py"},
                },
            },
        )
        assert blocked.status_code == 200
        res1 = blocked.json()["result"]
        assert res1["isError"] is True
        assert res1["structuredContent"]["status"] == "POLICY_GATE_PENDING"
        req_id = res1["structuredContent"]["approval_request_id"]

        # 2. Approve via authoritative PolicyGate
        grant = await app.state.nexus.policy_gate.process_dashboard_decision(
            request_id=req_id,
            action="approve",
            decided_by="owner",
        )
        assert grant is not None

        # 3. Re-call with approved request_id -> succeeds & consumes single-use grant
        allowed = await client.post(
            "/api/v1/mcp",
            headers=OPERATOR_HEADERS,
            json={
                "jsonrpc": "2.0",
                "id": 21,
                "method": "tools/call",
                "params": {
                    "name": "run_host_pytest",
                    "arguments": {
                        "target_path": "tests/api/test_openai_compat_router.py",
                        "approval_request_id": req_id,
                    },
                },
            },
        )
        assert allowed.status_code == 200
        res2 = allowed.json()["result"]
        assert res2["isError"] is False
        assert res2["structuredContent"]["passed"] is True


@pytest.mark.asyncio
async def test_mcp_system_health_exposes_no_secrets_or_host_paths():
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        resp = await client.post(
            "/api/v1/mcp",
            headers=OPERATOR_HEADERS,
            json={
                "jsonrpc": "2.0",
                "id": 30,
                "method": "tools/call",
                "params": {"name": "system_health", "arguments": {}},
            },
        )
        assert resp.status_code == 200
        res = resp.json()["result"]
        assert res["isError"] is False
        sc = res["structuredContent"]
        assert sc["status"] == "healthy"
        assert "resource_state" in sc
        raw_text = res["content"][0]["text"]
        assert os.environ["AZARK_API_KEY"] not in raw_text
        assert os.environ["AZARK_ADMIN_KEY"] not in raw_text
        assert "/home/" not in raw_text


@pytest.mark.asyncio
async def test_mcp_memory_promote_enforces_fail_closed_policy_gate_and_fingerprint(monkeypatch):
    import api.v1.mcp_router as mcp_router_mod

    fake_record = MagicMock()
    fake_record.model_dump.return_value = {"promotion_id": "prom-test-1", "subject": "MCP Policy"}
    mock_promoter = MagicMock()
    mock_promoter.promote = AsyncMock(return_value=fake_record)
    monkeypatch.setattr(mcp_router_mod, "ControlledMemoryPromoter", lambda: mock_promoter)

    base_args = {
        "subject": "MCP Policy",
        "content": "All mutating MCP tools require single-use PolicyGate grants.",
        "source_ref": "azark-shell-mcp",
        "sensitivity": "internal",
    }

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        # 1. Without approval -> fail closed & queue pending PolicyGate request
        blocked = await client.post(
            "/api/v1/mcp",
            headers=OPERATOR_HEADERS,
            json={
                "jsonrpc": "2.0",
                "id": 40,
                "method": "tools/call",
                "params": {"name": "memory_promote", "arguments": base_args},
            },
        )
        assert blocked.status_code == 200
        r1 = blocked.json()["result"]
        assert r1["isError"] is True
        assert r1["structuredContent"]["status"] == "POLICY_GATE_PENDING"
        req_id = r1["structuredContent"]["approval_request_id"]
        assert mock_promoter.promote.await_count == 0

        # 2. Operator approves via authoritative PolicyGate
        grant = await app.state.nexus.policy_gate.process_dashboard_decision(
            request_id=req_id,
            action="approve",
            decided_by="owner",
        )
        assert grant is not None

        # 3. Argument tamper with approved request_id -> rejected by SHA-256 fingerprint
        tampered = await client.post(
            "/api/v1/mcp",
            headers=OPERATOR_HEADERS,
            json={
                "jsonrpc": "2.0",
                "id": 41,
                "method": "tools/call",
                "params": {
                    "name": "memory_promote",
                    "arguments": {**base_args, "content": "TAMPERED CONTENT", "approval_request_id": req_id},
                },
            },
        )
        r_tamper = tampered.json()["result"]
        assert r_tamper["isError"] is True
        assert "fingerprint" in r_tamper["structuredContent"]["error"].lower()
        assert mock_promoter.promote.await_count == 0

        # 4. Exact matching arguments + approved request_id -> succeeds & consumes grant
        allowed = await client.post(
            "/api/v1/mcp",
            headers=OPERATOR_HEADERS,
            json={
                "jsonrpc": "2.0",
                "id": 42,
                "method": "tools/call",
                "params": {
                    "name": "memory_promote",
                    "arguments": {**base_args, "approval_request_id": req_id},
                },
            },
        )
        r_ok = allowed.json()["result"]
        assert r_ok["isError"] is False
        assert r_ok["structuredContent"]["status"] == "promoted"
        assert mock_promoter.promote.await_count == 1

        # 5. Replay with the same consumed grant -> blocked
        replay = await client.post(
            "/api/v1/mcp",
            headers=OPERATOR_HEADERS,
            json={
                "jsonrpc": "2.0",
                "id": 43,
                "method": "tools/call",
                "params": {
                    "name": "memory_promote",
                    "arguments": {**base_args, "approval_request_id": req_id},
                },
            },
        )
        r_replay = replay.json()["result"]
        assert r_replay["isError"] is True
        assert "consumed" in r_replay["structuredContent"]["error"].lower()
        assert mock_promoter.promote.await_count == 1


@pytest.mark.asyncio
async def test_mcp_github_ro_bridge_and_status_telemetry(monkeypatch):
    mcp_adapter = app.state.nexus.adapter_catalog.get("mcp_protocol")
    assert mcp_adapter is not None
    spec = mcp_adapter._servers.get("github_ro")
    assert spec is not None

    prev_enabled = spec.enabled
    prev_repo_allowlist = list(spec.repo_allowlist)
    prev_handler = mcp_adapter._transport_handler
    seen_calls = []

    async def _fake_transport(server_id, tool_name, arguments):
        seen_calls.append((server_id, tool_name, dict(arguments)))
        return {"commits": [{"sha": "96827d5", "repo": f"{arguments.get('owner')}/{arguments.get('repo')}"}]}

    try:
        spec.enabled = True
        spec.repo_allowlist = ["example-org/roadmap_os"]
        mcp_adapter._transport_handler = _fake_transport

        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            # 1. tools/list includes github_ro_* read-only bridge tools
            listed = await client.post(
                "/api/v1/mcp",
                headers=OPERATOR_HEADERS,
                json={"jsonrpc": "2.0", "id": 50, "method": "tools/list", "params": {}},
            )
            names = {t["name"] for t in listed.json()["result"]["tools"]}
            assert {
                "github_ro_list_commits",
                "github_ro_get_commit",
                "github_ro_get_file_contents",
                "github_ro_list_branches",
                "github_ro_list_issues",
                "github_ro_list_pull_requests",
            }.issubset(names)

            # 2. Default repo scope resolves to the configured allowlisted repository
            ok_call = await client.post(
                "/api/v1/mcp",
                headers=OPERATOR_HEADERS,
                json={
                    "jsonrpc": "2.0",
                    "id": 51,
                    "method": "tools/call",
                    "params": {"name": "github_ro_list_commits", "arguments": {"perPage": 2}},
                },
            )
            r_ok = ok_call.json()["result"]
            assert r_ok["isError"] is False, r_ok
            assert seen_calls[-1][0] == "github_ro"
            assert seen_calls[-1][1] == "list_commits"
            assert seen_calls[-1][2]["owner"] == "example-org"
            assert seen_calls[-1][2]["repo"] == "roadmap_os"

            # 3. Out-of-scope repo still blocked fail-closed by McpNexusAdapter repo_allowlist
            blocked = await client.post(
                "/api/v1/mcp",
                headers=OPERATOR_HEADERS,
                json={
                    "jsonrpc": "2.0",
                    "id": 52,
                    "method": "tools/call",
                    "params": {
                        "name": "github_ro_list_commits",
                        "arguments": {"owner": "torvalds", "repo": "linux"},
                    },
                },
            )
            r_blk = blocked.json()["result"]
            assert r_blk["isError"] is True
            assert "repo_allowlist" in r_blk["structuredContent"]["error"]

            # 4. /api/v1/shell/status and /api/v1/overview expose safe MCP server telemetry
            sh_resp = await client.get("/api/v1/shell/status", headers=OPERATOR_HEADERS)
            assert sh_resp.status_code == 200
            sh_mcp = sh_resp.json()["mcp_servers"]
            assert sh_mcp["data_state"] == "real"
            assert any(s["server_id"] == "github_ro" and s["read_only"] is True for s in sh_mcp["servers"])

            ov_resp = await client.get("/api/v1/overview", headers=OPERATOR_HEADERS)
            assert ov_resp.status_code == 200
            ov_mcp = ov_resp.json()["mcp"]
            assert ov_mcp["total_servers"] >= 1
            raw_ov = ov_resp.text
            assert os.environ["AZARK_API_KEY"] not in raw_ov
    finally:
        spec.enabled = prev_enabled
        spec.repo_allowlist = prev_repo_allowlist
        mcp_adapter._transport_handler = prev_handler


@pytest.mark.asyncio
async def test_mcp_m5_pg_and_redis_diagnostics(monkeypatch):
    import api.v1.mcp_router as mcp_mod

    async def _fake_pg(nexus, *, table_limit=10):
        return {
            "data_state": "real",
            "status": "healthy",
            "read_only": True,
            "database": "azark_db",
            "active_connections": 2,
            "total_user_tables": 3,
            "tables": [{"schema": "public", "table": "operator_task_journal", "live_rows": 5, "dead_rows": 0, "total_bytes": 16384}],
            "top_indexes": [],
        }

    async def _fake_redis_down():
        return {
            "data_state": "unavailable",
            "status": "unavailable",
            "read_only": True,
            "error": "Connection refused",
        }

    monkeypatch.setattr(mcp_mod, "_collect_pg_diagnostics", _fake_pg)
    monkeypatch.setattr(mcp_mod, "_collect_redis_diagnostics", _fake_redis_down)

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        pg_resp = await client.post(
            "/api/v1/mcp",
            headers=OPERATOR_HEADERS,
            json={"jsonrpc": "2.0", "id": 60, "method": "tools/call", "params": {"name": "pg_diagnostics", "arguments": {"limit": 5}}},
        )
        pg_res = pg_resp.json()["result"]
        assert pg_res["isError"] is False
        assert pg_res["structuredContent"]["read_only"] is True
        assert pg_res["structuredContent"]["database"] == "azark_db"

        rd_resp = await client.post(
            "/api/v1/mcp",
            headers=OPERATOR_HEADERS,
            json={"jsonrpc": "2.0", "id": 61, "method": "tools/call", "params": {"name": "redis_diagnostics", "arguments": {}}},
        )
        rd_res = rd_resp.json()["result"]
        assert rd_res["isError"] is True
        assert rd_res["structuredContent"]["data_state"] == "unavailable"


@pytest.mark.asyncio
async def test_mcp_m5_diagnostics_fail_closed_redaction_and_audit_events(monkeypatch):
    """Verify M5 diagnostics enforce fail-closed DSN resolution, error redaction, and mcp.* audit events."""
    import api.v1.mcp_router as mcp_mod

    # 1. URL credential redaction check
    sanitized = mcp_mod._sanitize_diagnostic_error(
        "connection failed for postgresql://azark_user:SuperSecretPass99@127.0.0.1:15432/azark_db"
    )
    assert "SuperSecretPass99" not in sanitized
    assert "postgresql://[REDACTED]@127.0.0.1:15432/azark_db" in sanitized

    # 2. Fail-closed when neither Nexus pool nor POSTGRES_URL is configured
    monkeypatch.delenv("POSTGRES_URL", raising=False)
    empty_nexus = type("EmptyNexus", (), {"postgres_db": None})()
    pg_missing = await mcp_mod._collect_pg_diagnostics(empty_nexus, table_limit=5)
    assert pg_missing["data_state"] == "unavailable"
    assert pg_missing["read_only"] is True
    assert "not configured" in pg_missing["error"]

    # 3. Verify mcp.tool.* and audit.mcp.tool_call emission + invalid limit guard
    published_events = []

    class _SpyBus:
        async def publish(self, event):
            published_events.append(event)

    async def _fake_pg(nexus, *, table_limit=10):
        return {
            "data_state": "real",
            "status": "healthy",
            "read_only": True,
            "database": "azark_db",
            "active_connections": 1,
            "total_user_tables": 4,
            "tables": [],
            "top_indexes": [],
        }

    monkeypatch.setattr(mcp_mod, "_collect_pg_diagnostics", _fake_pg)
    prev_bus = getattr(app.state.nexus, "event_bus", None) if getattr(app.state, "nexus", None) else None

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        # Ensure app startup has initialized app.state.nexus
        await client.post("/api/v1/mcp", headers=OPERATOR_HEADERS, json={"jsonrpc": "2.0", "id": 70, "method": "ping"})
        prev_bus = getattr(app.state.nexus, "event_bus", None)
        app.state.nexus.event_bus = _SpyBus()
        try:
            bad_limit = await client.post(
                "/api/v1/mcp",
                headers=OPERATOR_HEADERS,
                json={"jsonrpc": "2.0", "id": 71, "method": "tools/call", "params": {"name": "pg_diagnostics", "arguments": {"limit": "invalid"}}},
            )
            assert bad_limit.status_code == 200
            assert bad_limit.json()["result"]["isError"] is True

            ok_resp = await client.post(
                "/api/v1/mcp",
                headers=OPERATOR_HEADERS,
                json={"jsonrpc": "2.0", "id": 72, "method": "tools/call", "params": {"name": "pg_diagnostics", "arguments": {"limit": 5}}},
            )
            assert ok_resp.status_code == 200
            assert ok_resp.json()["result"]["isError"] is False
        finally:
            app.state.nexus.event_bus = prev_bus

    event_types = [getattr(ev, "type", None) for ev in published_events]
    assert "mcp.tool.started" in event_types
    assert "audit.mcp.tool_call" in event_types
    assert "mcp.tool.succeeded" in event_types
    audit_ev = next(ev for ev in published_events if getattr(ev, "type", None) == "audit.mcp.tool_call")
    assert audit_ev.data["server_id"] == "postgres_ro"
    assert audit_ev.data["tool_name"] == "pg_diagnostics"
    assert audit_ev.data["decision"] == "EXECUTED"
    assert audit_ev.data["call_id"].startswith("mcp-")
