from tests.conftest import TEST_EDGE_TOKEN
import os
import pytest
from fastapi.testclient import TestClient
from api.server import app
# در صورت وجود نام MemoryManager در فایل manager.py:
from core.memory.manager import MemoryManager as AzarkMemoryManager
client = TestClient(app)

def test_websocket_rejects_missing_token():
    with pytest.raises(Exception):
        with client.websocket_connect("/ws/stream/test_trace") as ws:
            pass

def test_websocket_rejects_invalid_token():
    with pytest.raises(Exception):
        with client.websocket_connect("/ws/stream/test_trace?token=wrong_token") as ws:
            pass

def test_websocket_accepts_valid_token():
    token = os.getenv("EDGE_AUTH_TOKEN", TEST_EDGE_TOKEN)
    with client.websocket_connect(f"/ws/stream/test_trace?token={token}") as ws:
        data = ws.receive_json()
        assert data["type"] == "connection_ack"
        assert data["status"] == "authenticated"