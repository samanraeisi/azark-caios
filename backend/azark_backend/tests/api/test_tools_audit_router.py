"""
API integration tests for AZK-R7 Dashboard endpoints:
- GET /api/v1/tools/contracts
- GET /api/v1/security/tool-audit
"""

from __future__ import annotations

from types import SimpleNamespace
from fastapi import FastAPI
from fastapi.testclient import TestClient

from tests.conftest import TEST_VIEWER_KEY
from api.v1.tools_router import router as tools_router
from core.security.tool_audit import OperatorToolAuditLedger
from core.tools.bounded_diagnostic_tools import (
    BoundedPytestTool,
    GitStatusInspectTool,
    WorkspaceListTool,
)
from core.tools.registry import ToolRegistry


def _build_test_app() -> FastAPI:
    app = FastAPI()
    registry = ToolRegistry()
    registry.register(GitStatusInspectTool())
    registry.register(BoundedPytestTool())
    registry.register(WorkspaceListTool())
    app.state.nexus = SimpleNamespace(tool_registry=registry)
    app.include_router(tools_router)
    return app


def test_tools_contracts_and_audit_endpoints(monkeypatch):
    monkeypatch.setenv("AZARK_AMBIENT_TRUST", "false")
    prev_store = OperatorToolAuditLedger._store
    OperatorToolAuditLedger.set_store(None)
    OperatorToolAuditLedger.clear_memory()

    try:
        app = _build_test_app()
        client = TestClient(app)

        # 1. Verify contracts catalog endpoint
        headers = {"X-AZARK-API-KEY": TEST_VIEWER_KEY}
        contracts_resp = client.get("/api/v1/tools/contracts", headers=headers)
        assert contracts_resp.status_code == 200
        body = contracts_resp.json()
        assert body["total"] == 3
        names = [c["name"] for c in body["contracts"]]
        assert names == ["bounded_pytest_run", "git_status_inspect", "workspace_list_files"]

        # 2. Trigger one allowed read-only inspection and one blocked medium-risk run
        registry: ToolRegistry = app.state.nexus.tool_registry
        registry.execute_tool("git_status_inspect")
        registry.execute_tool("bounded_pytest_run", target_path="tests/security/test_ambient_trust_hardening.py")

        # 3. Query audit endpoint with outcome filter
        blocked_resp = client.get("/api/v1/security/tool-audit", params={"outcome": "BLOCKED_POLICY"}, headers=headers)
        assert blocked_resp.status_code == 200
        audit_data = blocked_resp.json()
        assert audit_data["count"] == 1
        assert audit_data["events"][0]["tool_name"] == "bounded_pytest_run"
        assert audit_data["events"][0]["outcome"] == "BLOCKED_POLICY"

        # 4. Invalid outcome filter returns 400
        bad_resp = client.get("/api/v1/security/tool-audit", params={"outcome": "INVALID_STATE"}, headers=headers)
        assert bad_resp.status_code == 400
    finally:
        OperatorToolAuditLedger.clear_memory()
        OperatorToolAuditLedger.set_store(prev_store)
