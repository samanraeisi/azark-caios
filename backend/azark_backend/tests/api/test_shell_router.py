"""
Tests for AZARK AIOS Authenticated PTY Shell Router (/api/v1/shell/* & /ws/shell/{session_id}).
"""

from __future__ import annotations
# Credential-shaped values in this test module are DUMMY/TEST fixtures only.

import pytest

import os
from pathlib import Path

from fastapi.testclient import TestClient

os.environ.setdefault("AZARK_VIEWER_KEY", "test-viewer-key-2026")
os.environ.setdefault("AZARK_API_KEY", "test-operator-key-2026")  # DUMMY/TEST fixture
os.environ.setdefault("AZARK_ADMIN_KEY", "test-admin-key-2026")
os.environ.setdefault("EDGE_AUTH_TOKEN", "test-edge-token-2026")

from fastapi import FastAPI
from api.server import app as main_app
from api.v1.shell_router import router as shell_router, shell_manager

_shell_app = FastAPI()
_shell_app.include_router(shell_router)

VIEWER_HEADERS = {"X-AZARK-API-KEY": os.environ["AZARK_VIEWER_KEY"]}
OPERATOR_HEADERS = {"X-AZARK-API-KEY": os.environ["AZARK_API_KEY"]}
EDGE_TOKEN = os.environ["EDGE_AUTH_TOKEN"]


def test_shell_status_and_rbac():
    assert "/api/v1/shell/status" in main_app.openapi()["paths"]
    client = TestClient(_shell_app)
    assert client.get("/api/v1/shell/status").status_code == 401
    resp = client.get("/api/v1/shell/status", headers=VIEWER_HEADERS)
    assert resp.status_code == 200
    body = resp.json()
    assert body["status"] == "ok"
    assert "azark-auto" in body["models"]
    assert body["shell"]["mcp_bridge_enabled"] is True

    # Viewer cannot create PTY session (requires OPERATOR)
    forbidden = client.post(
        "/api/v1/shell/sessions",
        headers=VIEWER_HEADERS,
        json={"model_id": "azark-auto"},
    )
    assert forbidden.status_code == 403


def test_shell_pty_session_lifecycle_and_ws_io(monkeypatch):
    # Override launcher command with lightweight POSIX /bin/sh for deterministic fast test
    monkeypatch.setattr(shell_manager, "_build_command", lambda _dir, _model: ["/bin/sh"])
    with TestClient(_shell_app) as client:
        create_resp = client.post(
            "/api/v1/shell/sessions",
            headers=OPERATOR_HEADERS,
            json={"model_id": "azark-auto", "cols": 100, "rows": 30},
        )
        assert create_resp.status_code == 200, create_resp.text
        sid = create_resp.json()["session"]["session_id"]

        try:
            # Unauthenticated WS rejected (1008)
            ws_rejected = False
            try:
                with client.websocket_connect(f"/ws/shell/{sid}?token=wrong-token-value-1234"):
                    pass
            except Exception:
                ws_rejected = True
            assert ws_rejected is True

            # Authenticated WS receives ack and echoes PTY command output
            with client.websocket_connect(f"/ws/shell/{sid}?token={EDGE_TOKEN}") as ws:
                ack = ws.receive_json()
                assert ack["type"] == "session_ack"
                assert ack["session"]["session_id"] == sid

                ws.send_json({"type": "resize", "cols": 110, "rows": 32})
                ws.send_json({"type": "input", "data": "echo AZARK_PTY_LIVE_OK\n"})

                collected = ""
                for _ in range(15):
                    msg = ws.receive_json()
                    if msg.get("type") == "output":
                        collected += msg.get("data", "")
                        if "AZARK_PTY_LIVE_OK" in collected:
                            break
                assert "AZARK_PTY_LIVE_OK" in collected
        finally:
            del_resp = client.delete(f"/api/v1/shell/sessions/{sid}", headers=OPERATOR_HEADERS)
            assert del_resp.status_code == 200
            assert del_resp.json()["session"]["status"] == "TERMINATED"


@pytest.mark.asyncio
async def test_shell_session_lifecycle_emits_events_and_persists_memory(tmp_path):
    import asyncio
    from types import SimpleNamespace
    from api.v1.shell_router import ShellSessionManager

    published = []
    stored = []

    class _FakeBus:
        async def publish(self, event):
            ev_type = getattr(event, "type", None) or getattr(event, "event_type", None)
            published.append(ev_type)

    class _FakeMemory:
        async def store(self, **kwargs):
            stored.append(kwargs)

    fake_nexus = SimpleNamespace(event_bus=_FakeBus(), memory_service=_FakeMemory())
    mgr = ShellSessionManager()

    # 1) Non-zero exit should emit shell.session.started + shell.session.error and persist summary
    sess_err = await mgr.create_session(
        project_dir=tmp_path,
        model_id="azark-fast",
        created_by="tester",
        command_override=["/bin/sh", "-c", "echo failing-step; exit 2"],
        nexus=fake_nexus,
    )
    if sess_err.wait_task:
        await asyncio.wait_for(sess_err.wait_task, timeout=5.0)
    assert "shell.session.started" in published
    assert "shell.session.error" in published
    assert any(s.get("metadata", {}).get("session_id") == sess_err.session_id for s in stored)

    # 2) Explicit termination should emit shell.session.terminated and persist summary
    sess_term = await mgr.create_session(
        project_dir=tmp_path,
        model_id="azark-fast",
        created_by="tester",
        command_override=["/bin/sh", "-c", "sleep 30"],
        nexus=fake_nexus,
    )
    term_info = await mgr.terminate_session(sess_term.session_id, nexus=fake_nexus)
    assert term_info is not None
    assert term_info["status"] == "TERMINATED"
    assert "shell.session.terminated" in published
    assert any(s.get("metadata", {}).get("session_id") == sess_term.session_id for s in stored)
