"""
Black-box API & WebSocket Authentication Boundary Test Suite (AZK-R11A-API-AUTH-BOUNDARY-01).
Validates fail-closed RBAC (READ, OPERATOR, ADMIN), constant-time UTF-8 comparison,
WebSocket Origin + Edge token enforcement, single non-wildcard CORS middleware,
and fail-closed startup configuration checks without requiring live PostgreSQL.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from fastapi.middleware.cors import CORSMiddleware
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from api.server import create_app
from core.security.egress.state import NetworkSecurityState

VIEWER_KEY = "test-viewer-key-strong-2026-alpha"
OPERATOR_KEY = "test-operator-key-strong-2026-beta"
ADMIN_KEY = "test-admin-key-strong-2026-gamma"
EDGE_TOKEN = "test-edge-token-strong-2026-delta"


@pytest.fixture
def configured_env(monkeypatch):
    monkeypatch.setenv("AZARK_VIEWER_KEY", VIEWER_KEY)
    monkeypatch.setenv("AZARK_API_KEY", OPERATOR_KEY)
    monkeypatch.setenv("AZARK_ADMIN_KEY", ADMIN_KEY)
    monkeypatch.setenv("EDGE_AUTH_TOKEN", EDGE_TOKEN)
    monkeypatch.setenv("AZARK_ALLOWED_ORIGINS", "http://localhost:3000,http://127.0.0.1:3000")


@pytest.fixture
def client(configured_env):
    app = create_app()
    approval_store = SimpleNamespace(
        get_all_pending=AsyncMock(return_value=[]),
        get_request=AsyncMock(return_value=None),
    )
    policy_gate = SimpleNamespace(
        process_dashboard_decision=AsyncMock(return_value=None),
    )
    operator_stub = SimpleNamespace(
        boost_coordinator=SimpleNamespace(
            get_status=AsyncMock(return_value={"engine": "operator_boost_27b", "status": "ready"})
        ),
        journal=SimpleNamespace(
            list_tasks=AsyncMock(return_value=[]),
            get_task=AsyncMock(return_value=None),
        ),
        submit_task=AsyncMock(
            return_value=SimpleNamespace(model_dump=lambda mode="json": {"task_id": "op-test-01", "state": "COMPLETED"})
        ),
    )
    app.state.active_components = ["NexusGateway", "RoadMapOperator"]
    app.state.nexus = SimpleNamespace(
        agent_registry=SimpleNamespace(_agents={}),
        tool_registry=SimpleNamespace(_tools={}, get_all_contracts=lambda: []),
        approval_store=approval_store,
        policy_gate=policy_gate,
        operator=operator_stub,
        memory_manager=None,
        event_bus=None,
        submit=AsyncMock(return_value=None),
    )
    try:
        yield TestClient(app), app
    finally:
        NetworkSecurityState.active_owner_override = None


READ_ENDPOINTS = [
    ("GET", "/api/v1/status", None),
    ("GET", "/api/v1/overview", None),
    ("GET", "/api/v1/dag/active", None),
    ("GET", "/api/v1/memory/overview", None),
    ("POST", "/api/v1/memory/query", {"query": "policy"}),
    ("GET", "/api/v1/nomad/status", None),
    ("GET", "/api/nexus/security/network/status", None),
    ("GET", "/api/v1/tools/contracts", None),
    ("GET", "/api/v1/security/tool-audit", None),
    ("GET", "/api/v1/operator/boost/status", None),
    ("GET", "/api/v1/operator/tasks", None),
]

OPERATOR_ENDPOINTS = [
    ("GET", "/api/v1/security/permissions/pending", None),
    ("GET", "/api/v1/security/permissions/nonexistent-req-id", None),
    ("POST", "/api/v1/security/permissions/decision", {"request_id": "nonexistent-req-id", "decision": "approve"}),
    ("POST", "/api/v1/instruct", {"instruction": "status --kernel"}),
    ("POST", "/api/v1/memory/inject", {"type": "EPISODIC_FACT", "subject": "Auth test", "content": "Boundary check"}),
    ("POST", "/api/v1/operator/tasks", {"instruction": "Inspect git status"}),
]

ADMIN_ENDPOINTS = [
    ("POST", "/api/nexus/security/network/override", {"clear_override": True}),
]

ALL_HTTP_ENDPOINTS = READ_ENDPOINTS + OPERATOR_ENDPOINTS + ADMIN_ENDPOINTS


@pytest.mark.parametrize("method,path,body", ALL_HTTP_ENDPOINTS)
def test_unauthenticated_requests_rejected_401(client, method, path, body):
    tc, _ = client
    res = tc.request(method, path, json=body)
    assert res.status_code == 401, f"{method} {path} expected 401 without key, got {res.status_code}"


@pytest.mark.parametrize(
    "bad_headers",
    [
        {"X-AZARK-API-KEY": "x"},
        {"Authorization": "Bearer x"},
        {"X-AZARK-API-KEY": "random-invalid-key-123456"},
        {"Authorization": "Bearer random-invalid-key-123456"},
        [(b"x-azark-api-key", "کلید-غیر-اسکی-نامعتبر-۲۰۲۶".encode("utf-8"))],
        [(b"authorization", b"Bearer " + "کلید-غیر-اسکی-نامعتبر-۲۰۲۶".encode("utf-8"))],
    ],
)
@pytest.mark.parametrize("method,path,body", ALL_HTTP_ENDPOINTS)
def test_invalid_short_and_non_ascii_keys_rejected_401(client, bad_headers, method, path, body):
    tc, _ = client
    res = tc.request(method, path, headers=bad_headers, json=body)
    assert res.status_code == 401, (
        f"{method} {path} with headers={bad_headers} expected 401, got {res.status_code}"
    )


@pytest.mark.parametrize(
    "forged_header",
    [
        {"Authorization": "Bearer owner_x"},
        {"Authorization": "Bearer owner_anything_bypass"},
        {"X-AZARK-API-KEY": "owner_x"},
    ],
)
def test_forged_bearer_owner_prefix_rejected(client, forged_header):
    tc, _ = client
    for method, path, body in [
        ("POST", "/api/nexus/security/network/override", {"override_profile": "open_bridge"}),
        ("GET", "/api/v1/tools/contracts", None),
        ("POST", "/api/v1/instruct", {"instruction": "status --kernel"}),
    ]:
        res = tc.request(method, path, headers=forged_header, json=body)
        assert res.status_code in (401, 403), (
            f"{method} {path} allowed forged header {forged_header}: status={res.status_code}"
        )


@pytest.mark.parametrize(
    "legacy_key",
    [
        "azark-dev-admin-key-2026",
        "azark-dev-viewer-key-2026",
        "dev_secret_edge_token_2026",
    ],
)
@pytest.mark.parametrize("method,path,body", ALL_HTTP_ENDPOINTS)
def test_legacy_hardcoded_default_keys_rejected_401(client, legacy_key, method, path, body):
    tc, _ = client
    res = tc.request(method, path, headers={"X-AZARK-API-KEY": legacy_key}, json=body)
    assert res.status_code == 401, f"Legacy key {legacy_key} was not rejected on {method} {path}"


@pytest.mark.parametrize("method,path,body", ALL_HTTP_ENDPOINTS)
def test_edge_token_rejected_on_all_http_endpoints_401(client, method, path, body):
    tc, _ = client
    for headers in (
        {"X-AZARK-API-KEY": EDGE_TOKEN},
        {"Authorization": f"Bearer {EDGE_TOKEN}"},
    ):
        res = tc.request(method, path, headers=headers, json=body)
        assert res.status_code == 401, f"EDGE_AUTH_TOKEN must not authorize HTTP {method} {path}"


def test_rbac_hierarchy_enforced(client):
    tc, _ = client
    viewer_h = {"X-AZARK-API-KEY": VIEWER_KEY}
    operator_h = {"Authorization": f"Bearer {OPERATOR_KEY}"}
    admin_h = {"X-AZARK-API-KEY": ADMIN_KEY}

    # 1. VIEWER can access READ endpoints (not 401/403)
    for method, path, body in READ_ENDPOINTS:
        res = tc.request(method, path, headers=viewer_h, json=body)
        assert res.status_code not in (401, 403), f"VIEWER denied on {method} {path}: {res.status_code}"

    # 2. VIEWER is forbidden (403) on OPERATOR and ADMIN endpoints
    for method, path, body in OPERATOR_ENDPOINTS + ADMIN_ENDPOINTS:
        res = tc.request(method, path, headers=viewer_h, json=body)
        assert res.status_code == 403, f"VIEWER expected 403 on {method} {path}, got {res.status_code}"

    # 3. OPERATOR can access READ and OPERATOR endpoints (not 401/403)
    for method, path, body in READ_ENDPOINTS + OPERATOR_ENDPOINTS:
        res = tc.request(method, path, headers=operator_h, json=body)
        assert res.status_code not in (401, 403), f"OPERATOR denied on {method} {path}: {res.status_code}"

    # 4. OPERATOR is forbidden (403) on ADMIN endpoints
    for method, path, body in ADMIN_ENDPOINTS:
        res = tc.request(method, path, headers=operator_h, json=body)
        assert res.status_code == 403, f"OPERATOR expected 403 on {method} {path}, got {res.status_code}"

    # 5. ADMIN can access READ, OPERATOR, and ADMIN endpoints
    for method, path, body in ALL_HTTP_ENDPOINTS:
        res = tc.request(method, path, headers=admin_h, json=body)
        assert res.status_code not in (401, 403), f"ADMIN denied on {method} {path}: {res.status_code}"


def test_websocket_auth_and_origin_boundary(client):
    tc, _ = client

    # 1. Legacy unauthenticated /ws/stream must be removed
    with pytest.raises((WebSocketDisconnect, Exception)):
        with tc.websocket_connect("/ws/stream"):
            pass

    # 2. Missing token -> 1008
    with pytest.raises(WebSocketDisconnect) as exc_missing:
        with tc.websocket_connect("/ws/stream/trace-unauth", headers={"Origin": "http://localhost:3000"}):
            pass
    assert exc_missing.value.code == 1008

    # 3. Wrong token -> 1008
    with pytest.raises(WebSocketDisconnect) as exc_wrong:
        with tc.websocket_connect(
            "/ws/stream/trace-wrong?token=wrong-edge-token-123456",
            headers={"Origin": "http://localhost:3000"},
        ):
            pass
    assert exc_wrong.value.code == 1008

    # 4. Legacy default edge token -> 1008
    with pytest.raises(WebSocketDisconnect) as exc_legacy:
        with tc.websocket_connect(
            "/ws/stream/trace-legacy?token=dev_secret_edge_token_2026",
            headers={"Origin": "http://localhost:3000"},
        ):
            pass
    assert exc_legacy.value.code == 1008

    # 5. Valid token + disallowed Origin -> 1008 (D6)
    with pytest.raises(WebSocketDisconnect) as exc_origin:
        with tc.websocket_connect(
            f"/ws/stream/trace-bad-origin?token={EDGE_TOKEN}",
            headers={"Origin": "https://evil.example.com"},
        ):
            pass
    assert exc_origin.value.code == 1008

    # 6. Valid token + allowed Origin -> accepted
    with tc.websocket_connect(
        f"/ws/stream/trace-ok-origin?token={EDGE_TOKEN}",
        headers={"Origin": "http://localhost:3000"},
    ) as ws_ok:
        ack = ws_ok.receive_json()
        assert ack["status"] == "authenticated"
        assert ack["trace_id"] == "trace-ok-origin"

    # 7. Valid token + absent Origin (non-browser Edge worker) -> accepted (D6)
    with tc.websocket_connect(f"/ws/stream/trace-no-origin?token={EDGE_TOKEN}") as ws_edge:
        ack = ws_edge.receive_json()
        assert ack["status"] == "authenticated"
        assert ack["trace_id"] == "trace-no-origin"


def test_cors_single_middleware_no_wildcard(client):
    tc, app = client
    cors_middlewares = [m for m in app.user_middleware if m.cls is CORSMiddleware]
    assert len(cors_middlewares) == 1, f"Expected exactly 1 CORSMiddleware, found {len(cors_middlewares)}"
    allow_origins = cors_middlewares[0].kwargs.get("allow_origins", [])
    assert "*" not in allow_origins, f"Wildcard '*' forbidden in CORS allow_origins: {allow_origins}"

    evil_preflight = tc.options(
        "/api/v1/status",
        headers={
            "Origin": "https://evil.example.com",
            "Access-Control-Request-Method": "GET",
        },
    )
    assert evil_preflight.headers.get("access-control-allow-origin") != "*"
    assert evil_preflight.headers.get("access-control-allow-origin") != "https://evil.example.com"


@pytest.mark.parametrize(
    "bad_var,bad_val",
    [
        ("AZARK_ADMIN_KEY", ""),
        ("AZARK_ADMIN_KEY", "short-key"),
        ("AZARK_ADMIN_KEY", "CHANGE_ME_1234567890"),
        ("AZARK_ADMIN_KEY", "azark-dev-admin-key-2026"),
        ("AZARK_API_KEY", ""),
        ("AZARK_VIEWER_KEY", "placeholder_viewer_key"),
        ("EDGE_AUTH_TOKEN", "dev_secret_edge_token_2026"),
        ("AZARK_API_KEY", ADMIN_KEY),  # Duplicate key across roles must fail closed
    ],
)
def test_startup_fails_closed_on_invalid_keys(configured_env, monkeypatch, bad_var, bad_val):
    monkeypatch.setenv(bad_var, bad_val)
    app = create_app()

    async def _boot():
        async with app.router.lifespan_context(app):
            pass

    with pytest.raises(RuntimeError):
        asyncio.run(_boot())
