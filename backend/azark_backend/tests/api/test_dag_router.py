import pytest
from fastapi.testclient import TestClient
from api.server import app
from tests.conftest import TEST_VIEWER_KEY

def test_dag_active_endpoint_structure():
    """Validates the DAG active plan payload matches frontend typing contracts."""
    with TestClient(app) as client:
        res = client.get("/api/v1/dag/active", headers={"X-AZARK-API-KEY": TEST_VIEWER_KEY})
        assert res.status_code == 200
        data = res.json()

        assert data["status"] == "success"
        plan = data["active_plan"]
        assert plan is not None
        assert "plan_id" in plan
        assert "steps" in plan
        
        # Verify node structural integrity
        for step in plan["steps"]:
            assert "id" in step
            assert "name" in step
            assert "status" in step
            assert "dependencies" in step
