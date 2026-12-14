from tests.conftest import TEST_EDGE_TOKEN, TEST_OPERATOR_KEY
import pytest
from fastapi.testclient import TestClient
from api.server import app

def test_websocket_ai_streaming():
    """
    Validates that dispatching an instruction broadcasts received and completed
    lifecycle telemetry events over /ws/stream with valid envelope schema.
    """
    with TestClient(app) as client:
        with client.websocket_connect(f"/ws/stream/test-ws-stream?token={TEST_EDGE_TOKEN}") as websocket:
            assert websocket.receive_json()["type"] == "connection_ack"
            # Dispatch instruction to trigger real-time broadcast telemetry
            res = client.post(
                "/api/v1/instruct",
                headers={
                    "X-AZARK-API-KEY": TEST_OPERATOR_KEY,
                    "Authorization": f"Bearer {TEST_OPERATOR_KEY}",
                },
                json={
                    "instruction": "terminal_exec sysctl -w vm.swappiness=10",
                    "target_agent": "azark-dev-01",
                },
            )
            assert res.status_code == 200

            # Receive the two lifecycle broadcast events (received & completed)
            events = [websocket.receive_json(), websocket.receive_json()]
            event_types = [e.get("eventType") for e in events]
            assert "chat.instruction.received" in event_types
            assert "chat.instruction.completed" in event_types

            # Verify standard event envelope schema
            for event in events:
                assert "eventId" in event
                assert event.get("schemaVersion") == "1.0"
                assert "occurredAt" in event
                assert event.get("source") == "hermes.chat_shell"
                assert "trace_id" in event.get("payload", {})

            # Verify client frame transmission to direct_stream
            websocket.send_text('{"type": "client_ping"}')
