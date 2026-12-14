"""
AZARK OS — Comprehensive SENTINEL-PRISM Architecture Test Suite (AG06-03).
Covers:
1. Environment variable sanitization, size limits, and security proxy precedence.
2. Domain preset catalog expansion (PyPI, GitHub, Docs).
3. Structured NetworkPolicyAudit event ledger and truthful state reporting.
4. Dashboard Network Status API & Owner Override endpoints (RMO-DASHBOARD-DBP-001).
"""

import pytest
from tests.conftest import TEST_ADMIN_KEY
from rest_framework.test import APIClient
from rest_framework import status

from core.security.egress import (
    NetworkProfile,
    NetworkAccessRequest,
    NetworkPolicyResolver,
    EnvSanitizer,
    DomainPresets,
    NetworkAuditLedger,
)


def test_env_sanitizer_rules_and_proxy_stripping():
    """Validates regex, size limits, proxy stripping and trusted override precedence."""
    raw = {
        "VALID_VAR": "hello_world",
        "123_INVALID_KEY": "should_drop",
        "HTTP_PROXY": "http://evil-proxy:8080",
        "no_proxy": "localhost",
    }
    trusted = {"HTTP_PROXY": "http://127.0.0.1:18080"}

    sanitized, reasons = EnvSanitizer.sanitize(raw, trusted_security_env=trusted)

    assert "VALID_VAR" in sanitized
    assert "123_INVALID_KEY" not in sanitized
    assert sanitized["HTTP_PROXY"] == "http://127.0.0.1:18080"
    assert "no_proxy" not in sanitized
    assert len(reasons) >= 2


def test_env_masking_for_logs():
    """Verifies that sensitive keys are masked before logging."""
    # DUMMY/TEST values intentionally resemble credentials to exercise masking.
    env = {
        "OPENAI_API_KEY": "sk-secret123456",  # DUMMY/TEST fixture
        "DATABASE_PASSWORD": "supersecretpassword",
        "PUBLIC_HOST": "localhost",
    }
    masked = EnvSanitizer.mask_for_logging(env)
    assert masked["OPENAI_API_KEY"] == "********"
    assert masked["DATABASE_PASSWORD"] == "********"
    assert masked["PUBLIC_HOST"] == "localhost"


def test_presets_catalog_expansion():
    """Validates that requested presets inject pre-approved destination rules."""
    resolver = NetworkPolicyResolver()
    req = NetworkAccessRequest(
        requested_profile=NetworkProfile.SENTINEL_EGRESS,
        preset_names=["pypi", "github"]
    )
    decision = resolver.resolve(session_id="sess-preset", task_id="task-preset", request=req)

    assert decision.authorized_profile == NetworkProfile.SENTINEL_EGRESS
    assert decision.egress_policy is not None
    hosts = [rule.domain for rule in decision.egress_policy.allowed_destinations]
    assert "pypi.org" in hosts
    assert "github.com" in hosts


def test_network_audit_ledger_truthful_recording():
    """Verifies audit events record open_bridge vs filtered status truthfully."""
    NetworkAuditLedger.clear()
    resolver = NetworkPolicyResolver()

    # Open Bridge decision
    d_open = resolver.resolve(session_id="s-audit-1", task_id="t-audit-1")
    assert d_open.audit_event.is_unrestricted is True

    # Sentinel Egress decision
    req_egress = NetworkAccessRequest(requested_profile=NetworkProfile.SENTINEL_EGRESS)
    d_egress = resolver.resolve(session_id="s-audit-2", task_id="t-audit-2", request=req_egress)
    assert d_egress.audit_event.is_unrestricted is False

    events = NetworkAuditLedger.get_recent_events(limit=10)
    assert len(events) >= 2


def test_dashboard_network_status_and_owner_override_api():
    """Tests GET status and POST owner override on RMO-DASHBOARD-DBP-001 endpoint."""
    client = APIClient()

    # 1. GET network status
    res = client.get("/security/network/status/")
    assert res.status_code == status.HTTP_200_OK
    data = res.json()
    assert data["current_default_profile"] == "open_bridge"
    assert "pypi" in data["presets_catalog"]
    assert data["operational_balance_mode"] is True

    # 2. Unauthorized POST rejected
    res_unauth = client.post("/security/network/override/", {"override_profile": "isolated"})
    assert res_unauth.status_code == status.HTTP_403_FORBIDDEN

    # 3. Authorized Owner override
    client.credentials(HTTP_AUTHORIZATION=f"Bearer {TEST_ADMIN_KEY}")
    res_auth = client.post("/security/network/override/", {"override_profile": "isolated"})
    assert res_auth.status_code == status.HTTP_200_OK
    assert res_auth.json()["active_owner_override"] == "isolated"

    # Reset override
    client.post("/security/network/override/", {"clear_override": True})
