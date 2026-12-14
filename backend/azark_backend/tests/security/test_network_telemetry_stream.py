from tests.conftest import TEST_ADMIN_KEY, TEST_EDGE_TOKEN
import pytest
from uuid import uuid4
from fastapi.testclient import TestClient
from api.server import app
from core.security.egress import NetworkAuditLedger, NetworkPolicyAuditEvent, NetworkProfile

def test_websocket_sentinel_audit_event_streaming():
    """Validates real-time broadcast of network audit events over /ws/stream."""
    with TestClient(app) as client:
        with client.websocket_connect(f"/ws/stream/test-net-telemetry?token={TEST_EDGE_TOKEN}") as websocket:
            assert websocket.receive_json()["type"] == "connection_ack"
            test_task_id = f"task-stream-{uuid4().hex[:6]}"
            audit_event = NetworkPolicyAuditEvent(
                session_id="session-telemetry-test",
                task_id=test_task_id,
                requested_profile=NetworkProfile.SENTINEL_EGRESS,
                authorized_profile=NetworkProfile.SENTINEL_EGRESS,
                effective_network_mode="bridge",
                decision_source="owner_override",
                reason="WebSocket telemetry verification",
            )

            NetworkAuditLedger.record(audit_event)

            streamed_msg = websocket.receive_json()
            assert streamed_msg["eventType"] == "security.sentinel.audit_event"
            assert streamed_msg["schemaVersion"] == "1.0"
            assert streamed_msg["source"] == "sentinel.network_audit"
            assert streamed_msg["payload"]["task_id"] == test_task_id
            assert streamed_msg["payload"]["authorized_profile"] == "sentinel_egress"

def test_websocket_sentinel_override_mutation_streaming():
    """Validates real-time broadcast when owner override is set via REST API."""
    with TestClient(app) as client:
        with client.websocket_connect(f"/ws/stream/test-net-telemetry?token={TEST_EDGE_TOKEN}") as websocket:
            assert websocket.receive_json()["type"] == "connection_ack"
            res = client.post(
                "/api/nexus/security/network/override",
                headers={"Authorization": f"Bearer {TEST_ADMIN_KEY}"},
                json={"override_profile": "isolated"},
            )
            assert res.status_code == 200

            # Collect emitted events (audit event and override update)
            received_types = []
            for _ in range(2):
                msg = websocket.receive_json()
                received_types.append(msg.get("eventType"))

            assert "security.sentinel.audit_event" in received_types
            assert "security.sentinel.override_updated" in received_types
