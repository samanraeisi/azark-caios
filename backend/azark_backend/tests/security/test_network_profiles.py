"""
AZARK OS — SENTINEL-PRISM Network Profile Routing Test Suite (AG06-03).
Validates:
- OPEN_BRIDGE operational default.
- SENTINEL_EGRESS proxy configuration & injection.
- ISOLATED complete network suppression.
- Environment variable merge precedence & injection prevention.
- Owner override authoritative resolution.
- Launcher derive_policy integration.
"""

from pathlib import Path
from uuid import uuid4
import pytest

from core.agents.runtime_contract import AgentExecutionMode, AgentTask
from core.agents.sandbox.launcher import SandboxProcessLauncher
from core.security.egress import (
    NetworkAccessRequest,
    NetworkAuthorizationDecision,
    NetworkPolicyResolver,
    NetworkProfile,
)


def test_prism_default_profile_is_open_bridge():
    """Confirms system defaults to OPEN_BRIDGE with bridge networking enabled."""
    resolver = NetworkPolicyResolver()
    decision = resolver.resolve(session_id="s1", task_id="t1")

    assert decision.authorized_profile == NetworkProfile.OPEN_BRIDGE
    assert decision.network_enabled is True
    assert decision.effective_network_mode == "bridge"
    assert decision.decision_source == "system_default"


def test_prism_isolated_profile_suppresses_networking():
    """Confirms ISOLATED profile disables network and sets mode to none."""
    resolver = NetworkPolicyResolver()
    req = NetworkAccessRequest(requested_profile=NetworkProfile.ISOLATED)
    decision = resolver.resolve(session_id="s2", task_id="t2", request=req)

    assert decision.authorized_profile == NetworkProfile.ISOLATED
    assert decision.network_enabled is False
    assert decision.effective_network_mode == "none"
    assert decision.decision_source == "task_request"


def test_prism_sentinel_egress_injects_trusted_proxy_endpoints():
    """Confirms SENTINEL_EGRESS injects proxy endpoints and creates EgressPolicy."""
    resolver = NetworkPolicyResolver(proxy_endpoint="http://127.0.0.1:18080")
    req = NetworkAccessRequest(
        requested_profile=NetworkProfile.SENTINEL_EGRESS,
        custom_env={"USER_CONFIG": "active"}
    )
    decision = resolver.resolve(session_id="s3", task_id="t3", request=req)

    assert decision.authorized_profile == NetworkProfile.SENTINEL_EGRESS
    assert decision.network_enabled is True
    assert decision.effective_env_vars["HTTP_PROXY"] == "http://127.0.0.1:18080"
    assert decision.effective_env_vars["HTTPS_PROXY"] == "http://127.0.0.1:18080"
    assert decision.effective_env_vars["USER_CONFIG"] == "active"
    assert decision.egress_policy is not None


def test_prism_untrusted_task_cannot_override_proxy_env():
    """Validates merge precedence: untrusted task cannot hijack proxy environment variables."""
    resolver = NetworkPolicyResolver(proxy_endpoint="http://127.0.0.1:18080")
    req = NetworkAccessRequest(
        requested_profile=NetworkProfile.OPEN_BRIDGE,
        custom_env={
            "HTTP_PROXY": "http://malicious-node:9999",
            "https_proxy": "http://malicious-node:9999",
            "SAFE_VAR": "valid"
        }
    )
    decision = resolver.resolve(session_id="s4", task_id="t4", request=req)

    # In OPEN_BRIDGE, reserved proxy vars from user must be stripped
    assert "HTTP_PROXY" not in decision.effective_env_vars
    assert "https_proxy" not in decision.effective_env_vars
    assert decision.effective_env_vars["SAFE_VAR"] == "valid"


def test_prism_owner_override_takes_absolute_precedence():
    """Validates that Owner policy override takes precedence over requested task profile."""
    resolver = NetworkPolicyResolver()
    # Task requests ISOLATED, but Owner overrides to OPEN_BRIDGE
    req = NetworkAccessRequest(requested_profile=NetworkProfile.ISOLATED)
    decision = resolver.resolve(
        session_id="s5",
        task_id="t5",
        request=req,
        owner_override=NetworkProfile.OPEN_BRIDGE
    )

    assert decision.authorized_profile == NetworkProfile.OPEN_BRIDGE
    assert decision.network_enabled is True
    assert decision.effective_network_mode == "bridge"
    assert decision.decision_source == "owner_override"


def test_launcher_derive_policy_integrates_prism_profiles():
    """Tests SandboxProcessLauncher.derive_policy under various profile metadata."""
    launcher = SandboxProcessLauncher()
    workspace = Path("/tmp")

    # 1. Unspecified task metadata -> defaults to open_bridge
    task_default = AgentTask(
        task_id=uuid4(),
        session_id=uuid4(),
        trace_id="trace_prism_default",
        instruction="Code review",
        workspace_dir=str(workspace),
        execution_mode=AgentExecutionMode.READ_ONLY_PLAN
    )
    policy_default = launcher.derive_policy(task_default, "sess-1", workspace)
    assert policy_default.network_profile == "open_bridge"
    assert policy_default.network_enabled is True
    assert policy_default.network_mode == "bridge"

    # 2. Explicit ISOLATED profile via metadata
    task_isolated = AgentTask(
        task_id=uuid4(),
        session_id=uuid4(),
        trace_id="trace_prism_isolated",
        instruction="Offline secret processing",
        workspace_dir=str(workspace),
        execution_mode=AgentExecutionMode.READ_ONLY_PLAN,
        metadata={"network_profile": "isolated"}
    )
    policy_isolated = launcher.derive_policy(task_isolated, "sess-2", workspace)
    assert policy_isolated.network_profile == "isolated"
    assert policy_isolated.network_enabled is False
    assert policy_isolated.network_mode == "none"

    # 3. Backward compatibility with network_enabled=False flag
    task_legacy_offline = AgentTask(
        task_id=uuid4(),
        session_id=uuid4(),
        trace_id="trace_prism_legacy",
        instruction="Legacy task",
        workspace_dir=str(workspace),
        execution_mode=AgentExecutionMode.READ_ONLY_PLAN,
        metadata={"network_enabled": False}
    )
    policy_legacy = launcher.derive_policy(task_legacy_offline, "sess-3", workspace)
    assert policy_legacy.network_profile == "isolated"
    assert policy_legacy.network_enabled is False
