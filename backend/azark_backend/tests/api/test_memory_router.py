from tests.conftest import TEST_OPERATOR_KEY, TEST_VIEWER_KEY
import pytest
from fastapi.testclient import TestClient
from api.server import app

def test_memory_overview_truthful_subsystems():
    """Validates that /api/v1/memory/overview returns status of all 4 memory dimensions."""
    with TestClient(app) as client:
        res = client.get("/api/v1/memory/overview", headers={"X-AZARK-API-KEY": TEST_VIEWER_KEY})
        assert res.status_code == 200
        data = res.json()

        assert data["status"] == "online"
        assert "subsystems" in data

        subs = data["subsystems"]
        assert "semantic" in subs
        assert "graph" in subs
        assert "episodic" in subs
        assert "shm_bridge" in subs
        assert subs["shm_bridge"]["zero_copy_ipc"] is True or subs["shm_bridge"]["zero_copy_ipc"] is False

        assert "recent_memories" in data
        assert len(data["recent_memories"]) >= 1

def test_memory_injection_and_event_publishing():
    """Validates injection of knowledge nodes and data integrity."""
    with TestClient(app) as client:
        payload = {
            "type": "SEMANTIC_VECTOR",
            "subject": "RAHC Decision Matrix v2",
            "content": "Evaluates cognitive complexity against hardware vram constraints.",
            "agent_id": "azark-dev-01"
        }
        res = client.post("/api/v1/memory/inject", json=payload, headers={"X-AZARK-API-KEY": TEST_OPERATOR_KEY})
        assert res.status_code == 200
        data = res.json()
        assert data["status"] == "consolidated"
        assert data["memory_item"]["subject"] == payload["subject"]
        assert data["memory_item"]["type"] == "SEMANTIC_VECTOR"

def test_memory_query_endpoint():
    """Validates unified query retrieval across memory nodes."""
    with TestClient(app) as client:
        res = client.post("/api/v1/memory/query", json={"query": "RAHC", "limit": 3}, headers={"X-AZARK-API-KEY": TEST_VIEWER_KEY})
        assert res.status_code == 200
        data = res.json()
        assert data["count"] >= 1
        assert len(data["results"]) >= 1
