from tests.conftest import TEST_ADMIN_KEY, TEST_VIEWER_KEY
import pytest
from fastapi.testclient import TestClient
from api.server import app
from core.security.egress import NetworkSecurityState, NetworkProfile

def test_overview_telemetry_endpoint_truthful_contract():
    """Validates that /api/v1/overview returns live hardware, agent, approval, and security metrics."""
    NetworkSecurityState.active_owner_override = None

    with TestClient(app) as client:
        res = client.get("/api/v1/overview", headers={"X-AZARK-API-KEY": TEST_VIEWER_KEY})
        assert res.status_code == 200
        data = res.json()

        assert data["status"] == "online"
        assert data["runtime"].startswith("Nexus Canonical")

        # Verify AI Core structure
        assert "ai_core" in data
        assert data["ai_core"]["state"] in ["IDLE", "ACTIVE_STREAM", "EXECUTING", "WAITING_APPROVAL"]
        assert "NexusGateway" in data["ai_core"]["active_components"]

        # Verify Hardware metrics from psutil
        hw = data["hardware"]
        assert hw["cpu_cores"] >= 1
        assert hw["ram_total_mb"] > 0
        assert 0.0 <= hw["ram_percent"] <= 100.0
        assert hw["disk_total_gb"] > 0

        # Verify Registered Agents & Tools
        assert isinstance(data["agents"], list)
        assert len(data["agents"]) >= 1
        assert data["agents"][0]["agent_id"] == "azark-dev-01"
        assert isinstance(data["tools"], list)
        assert len(data["tools"]) >= 1

        # Verify Approvals & Security summary
        assert "approvals" in data
        assert "pending_count" in data["approvals"]
        assert "security" in data
        assert data["security"]["effective_profile"] in ["open_bridge", "sentinel_egress", "isolated"]

def test_overview_reflects_security_override_changes():
    """Validates that changing owner network override is immediately reflected in /api/v1/overview."""
    with TestClient(app) as client:
        # Set override to isolated
        override_res = client.post(
            "/api/nexus/security/network/override",
            headers={"Authorization": f"Bearer {TEST_ADMIN_KEY}"},
            json={"override_profile": "isolated"},
        )
        assert override_res.status_code == 200

        overview_res = client.get("/api/v1/overview", headers={"X-AZARK-API-KEY": TEST_VIEWER_KEY})
        assert overview_res.status_code == 200
        sec = overview_res.json()["security"]
        assert sec["owner_override"] == "isolated"
        assert sec["effective_profile"] == "isolated"

        # Clear override and restore clean state
        client.post(
            "/api/nexus/security/network/override",
            headers={"Authorization": f"Bearer {TEST_ADMIN_KEY}"},
            json={"clear_override": True},
        )
        NetworkSecurityState.active_owner_override = None
