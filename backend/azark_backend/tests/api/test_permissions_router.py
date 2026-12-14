from tests.conftest import TEST_OPERATOR_KEY
import pytest
from uuid import uuid4
from fastapi.testclient import TestClient
from api.server import app
from core.agents.runtime_contract import AgentPermissionRequest
from core.security.execution_context import generate_action_fingerprint

AUTH_HEADERS = {"X-AZARK-API-KEY": TEST_OPERATOR_KEY}
BEARER_HEADERS = {"Authorization": f"Bearer {TEST_OPERATOR_KEY}"}


def test_permissions_pending_listing_empty_or_active():
    """Validates that GET /api/v1/security/permissions/pending returns structured list."""
    with TestClient(app) as client:
        res = client.get("/api/v1/security/permissions/pending", headers=AUTH_HEADERS)
        assert res.status_code == 200
        data = res.json()
        assert data["status"] == "success"
        assert isinstance(data["pending_requests"], list)


def test_permission_decision_requires_valid_authentication():
    """Validates that unauthenticated requests to /decision are rejected with 401."""
    with TestClient(app) as client:
        res = client.post("/api/v1/security/permissions/decision", json={
            "request_id": "test-req-01",
            "decision": "approve"
        })
        assert res.status_code == 401


def test_permission_decision_lifecycle_approve_flow():
    """Validates complete approval flow - grant issuance - and replay prevention (409)."""
    with TestClient(app) as client:
        req_id = f"req-{uuid4().hex[:8]}"
        task_id = f"task-{uuid4().hex[:8]}"
        action_args = {"command": "sysctl -w vm.swappiness=10"}
        fp = generate_action_fingerprint(task_id, req_id, "terminal_exec", action_args)

        perm_req = AgentPermissionRequest(
            session_id="sess-test",
            transport_request_id=req_id,
            tool_name="terminal_exec",
            tool_arguments=action_args,
            action_fingerprint=fp,
            metadata={"task_id": task_id}
        )

        # Inject into canonical runtime store
        nexus = app.state.nexus
        import asyncio
        asyncio.run(nexus.approval_store.add_request(perm_req, task_id=task_id))

        # 1. Verify it appears in pending listing
        list_res = client.get("/api/v1/security/permissions/pending", headers=AUTH_HEADERS)
        assert list_res.status_code == 200
        pending_ids = [r["request_id"] for r in list_res.json()["pending_requests"]]
        assert req_id in pending_ids

        # 2. Approve request via API (Client does NOT supply task_id)
        decision_res = client.post(
            "/api/v1/security/permissions/decision",
            headers=AUTH_HEADERS,
            json={
                "request_id": req_id,
                "decision": "approve",
                "reason": "Operator maintenance window"
            }
        )
        assert decision_res.status_code == 200
        data = decision_res.json()
        assert data["status"] == "APPROVED"
        assert data["grant_id"] is not None
        assert data["tool_name"] == "terminal_exec"

        # 3. Duplicate decision is blocked with 409 Conflict
        repeat_res = client.post(
            "/api/v1/security/permissions/decision",
            headers=AUTH_HEADERS,
            json={
                "request_id": req_id,
                "decision": "approve"
            }
        )
        assert repeat_res.status_code == 409


def test_permission_decision_lifecycle_reject_flow():
    """Validates rejection flow resulting in no grant and halted state."""
    with TestClient(app) as client:
        req_id = f"req-{uuid4().hex[:8]}"
        task_id = f"task-{uuid4().hex[:8]}"
        action_args = {"path": "/etc/shadow"}
        fp = generate_action_fingerprint(task_id, req_id, "write_file", action_args)

        perm_req = AgentPermissionRequest(
            session_id="sess-test-rej",
            transport_request_id=req_id,
            tool_name="write_file",
            tool_arguments=action_args,
            action_fingerprint=fp,
            metadata={"task_id": task_id}
        )

        nexus = app.state.nexus
        import asyncio
        asyncio.run(nexus.approval_store.add_request(perm_req, task_id=task_id))

        # Reject request
        res = client.post(
            "/api/v1/security/permissions/decision",
            headers=BEARER_HEADERS,
            json={
                "request_id": req_id,
                "decision": "reject",
                "reason": "Security boundary violation"
            }
        )
        assert res.status_code == 200
        data = res.json()
        assert data["status"] == "REJECTED"
        assert data["grant_id"] is None
