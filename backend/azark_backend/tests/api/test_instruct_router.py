from tests.conftest import TEST_ADMIN_KEY, TEST_EDGE_TOKEN
import pytest
from fastapi.testclient import TestClient
from api.server import app

def test_instruct_deterministic_d0_execution():
    """Validates that /api/v1/instruct processes D0 deterministic check truthfully."""
    with TestClient(app) as client:
        res = client.post(
            "/api/v1/instruct",
            headers={"X-AZARK-API-KEY": TEST_ADMIN_KEY},
            json={
                "instruction": "status --kernel-inodes --verify-eventbus-singleton",
                "target_agent": "azark-dev-01"
            }
        )
        assert res.status_code == 200
        data = res.json()
        assert data["status"] == "success"
        assert "D0 DETERMINISTIC KERNEL CHECK" in data["result"]
        assert data["agent_used"] == "azark-dev-01"

def test_instruct_websocket_lifecycle_streaming():
    """Validates that dispatching an instruction broadcasts received and completed events over /ws/stream."""
    with TestClient(app) as client:
        with client.websocket_connect(f"/ws/stream/test-instruct-trace?token={TEST_EDGE_TOKEN}") as ws:
            assert ws.receive_json()["type"] == "connection_ack"
            res = client.post(
                "/api/v1/instruct",
                headers={"Authorization": f"Bearer {TEST_ADMIN_KEY}"},
                json={
                    "instruction": "terminal_exec sysctl -w vm.swappiness=10",
                    "target_agent": "azark-dev-01"
                }
            )
            assert res.status_code == 200

            events = [ws.receive_json(), ws.receive_json()]
            event_types = [e.get("eventType") for e in events]
            assert "chat.instruction.received" in event_types
            assert "chat.instruction.completed" in event_types
