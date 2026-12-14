from tests.conftest import TEST_VIEWER_KEY
import pytest
from fastapi import FastAPI, Depends
from fastapi.testclient import TestClient
from core.security.auth import require_scopes, get_current_user
from core.security.permissions import SecurityScope

# Initialize a dummy FastAPI app to test the security dependencies
app = FastAPI()

# Create a protected endpoint requiring MEMORY_READ scope
@app.get("/secure-data", dependencies=[Depends(require_scopes([SecurityScope.MEMORY_READ]))])
def read_secure_data():
    """Dummy endpoint to test RBAC and valid authentication."""
    return {"message": "Success"}

# Create a protected endpoint requiring AGENT_EXECUTE scope
@app.get("/execute", dependencies=[Depends(require_scopes([SecurityScope.AGENT_EXECUTE]))])
def execute_agent():
    """Dummy endpoint to test forbidden access (403)."""
    return {"message": "Executed"}

# Initialize the test client
client = TestClient(app)

def test_missing_api_key_returns_401():
    """Ensure requests without an API key are rejected with 401 Unauthorized."""
    response = client.get("/secure-data")
    assert response.status_code == 401

def test_invalid_api_key_returns_401():
    """Ensure requests with an incorrect API key are rejected with 401 Unauthorized."""
    response = client.get("/secure-data", headers={"X-AZARK-API-KEY": "wrong-key"})
    assert response.status_code == 401

def test_valid_key_allows_access():
    """Ensure a valid API key with the correct scope grants access and returns 200 OK."""
    # Using the viewer key which has MEMORY_READ scope
    response = client.get("/secure-data", headers={"X-AZARK-API-KEY": TEST_VIEWER_KEY})
    assert response.status_code == 200
    assert response.json() == {"message": "Success"}
    
def test_valid_key_with_insufficient_scopes_returns_403():
    """Ensure a valid API key without the required scope is rejected with 403 Forbidden."""
    # The viewer key does not have the AGENT_EXECUTE scope, so this must return 403
    response = client.get("/execute", headers={"X-AZARK-API-KEY": TEST_VIEWER_KEY})
    assert response.status_code == 403