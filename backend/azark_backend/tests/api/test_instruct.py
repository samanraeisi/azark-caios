from tests.conftest import TEST_ADMIN_KEY, TEST_VIEWER_KEY
import pytest
from fastapi.testclient import TestClient
from api.server import app

def test_instruct_without_auth_fails():
    """
    Ensure that the /instruct endpoint rejects unauthorized access.
    Uses the TestClient within a context manager to trigger OS lifespan.
    """
    with TestClient(app) as client:
        payload = {"instruction": "Analyze this code."}
        response = client.post("/api/v1/instruct", json=payload)
        assert response.status_code == 401

def test_instruct_with_insufficient_scope_fails():
    """
    Ensure viewer keys cannot execute agents due to scope restrictions.
    """
    with TestClient(app) as client:
        payload = {"instruction": "Analyze this code."}
        headers = {"X-AZARK-API-KEY": TEST_VIEWER_KEY}
        response = client.post("/api/v1/instruct", json=payload, headers=headers)
        assert response.status_code == 403

def test_instruct_with_valid_auth_succeeds():
    """
    Ensure admin keys can execute agents and receive a structured response.
    The 'with' block ensures AzarkKernel and CoreBrain are fully booted.
    """
    with TestClient(app) as client:
        payload = {"instruction": "Initialize core systems.", "target_agent": "DeveloperAgent"}
        headers = {"X-AZARK-API-KEY": TEST_ADMIN_KEY}
        
        response = client.post("/api/v1/instruct", json=payload, headers=headers)
        
        assert response.status_code == 200
        data = response.json()
        
        # Verify the structured schema requirements
        assert data["status"] == "success"
        assert data["agent_used"] == "DeveloperAgent"
        assert isinstance(data["result"], str)
        assert len(data["result"]) > 0
        