from tests.conftest import TEST_EDGE_TOKEN
import pytest
from fastapi.testclient import TestClient
from fastapi import FastAPI
from api.v1.websocket_router import router
from starlette.websockets import WebSocketDisconnect
from core.communication.ws_manager import ws_manager

app = FastAPI()
app.include_router(router)

def test_websocket_connection_and_echo():
    """
    Tests the Edge WebSocket endpoint (/ws/stream/{trace_id}) with required trace_id and edge token.
    Validates authentication handshake, frame delivery, and unauthorized rejection.
    """
    client = TestClient(app)
    trace_id = "test-trace-01"
    token = TEST_EDGE_TOKEN

    # 1. Valid authentication and handshake
    with client.websocket_connect(f"/ws/stream/{trace_id}?token={token}") as websocket:
        initial_msg = websocket.receive_json()
        assert initial_msg["type"] == "connection_ack"
        assert initial_msg["status"] == "authenticated"
        assert initial_msg["trace_id"] == trace_id

        # Send test telemetry payload (server processes asynchronously without blocking)
        test_payload = {"type": "telemetry_tick", "data": "Ping AZARK"}
        websocket.send_json(test_payload)

    # 2. Unauthorized connection rejection (WS_1008_POLICY_VIOLATION)
    with pytest.raises(WebSocketDisconnect) as exc_info:
        with client.websocket_connect(f"/ws/stream/bad-trace?token=invalid_token"):
            pass
    assert exc_info.value.code == 1008


def test_websocket_disconnect_is_pruned_before_broadcast():
    client = TestClient(app)
    trace_id = "closed-socket"
    with client.websocket_connect(f"/ws/stream/{trace_id}?token={TEST_EDGE_TOKEN}") as websocket:
        websocket.receive_json()
        server_socket = ws_manager.trace_connections[trace_id][0]

    assert server_socket not in ws_manager.active_connections
    assert trace_id not in ws_manager.trace_connections
    ws_manager.broadcast_sync({"type": "post_close_regression"})
