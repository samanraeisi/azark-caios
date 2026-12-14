"""
AZARK OS — SENTINEL-PRISM Network Access Profiles & Policy Routing (AG06-03).
Enforces owner-controlled network operational balance:
- OPEN_BRIDGE: Unrestricted default for agility.
- SENTINEL_EGRESS: Mediated through SentinelEgressProxy.
- ISOLATED: Complete container network isolation.
"""

from __future__ import annotations

from enum import Enum
from typing import Any, Dict, List, Optional
from uuid import UUID, uuid4
from pydantic import BaseModel, Field

from core.security.egress.models import EgressPolicy, NetworkDestinationRule
from core.security.egress.presets import DomainPresets
from core.security.egress.env_sanitizer import EnvSanitizer
from core.security.egress.types import NetworkProfile
from core.security.egress.audit import NetworkPolicyAuditEvent, NetworkAuditLedger





class NetworkAccessRequest(BaseModel):
    """Task-level network request metadata."""
    requested_profile: Optional[NetworkProfile] = None
    custom_env: Dict[str, str] = Field(default_factory=dict)
    requested_destinations: List[NetworkDestinationRule] = Field(default_factory=list)
    preset_names: List[str] = Field(default_factory=list)
    reason: Optional[str] = None


class NetworkAuthorizationDecision(BaseModel):
    """Authoritative resolution result for a sandbox execution session."""
    decision_id: UUID = Field(default_factory=uuid4)
    session_id: str
    task_id: str
    requested_profile: NetworkProfile
    authorized_profile: NetworkProfile
    decision_source: str = "system_default"
    effective_network_mode: str = "bridge"
    network_enabled: bool = True
    effective_env_vars: Dict[str, str] = Field(default_factory=dict)
    egress_policy: Optional[EgressPolicy] = None
    reason: Optional[str] = None
    audit_event: Optional[NetworkPolicyAuditEvent] = None


class NetworkPolicyResolver:
    """Central resolution engine determining effective container network configuration."""

    def __init__(
        self,
        default_profile: NetworkProfile = NetworkProfile.OPEN_BRIDGE,
        proxy_endpoint: Optional[str] = "http://127.0.0.1:18080",
    ):
        self.default_profile = default_profile
        self.proxy_endpoint = proxy_endpoint

    def resolve(
        self,
        session_id: str,
        task_id: str,
        request: Optional[NetworkAccessRequest] = None,
        owner_override: Optional[NetworkProfile] = None,
    ) -> NetworkAuthorizationDecision:
        req_profile = request.requested_profile if (request and request.requested_profile) else self.default_profile

        # 1. Authority resolution: Owner Override > Task Request > System Default
        if owner_override:
            authorized = owner_override
            source = "owner_override"
        elif request and request.requested_profile:
            authorized = request.requested_profile
            source = "task_request"
        else:
            authorized = self.default_profile
            source = "system_default"

        raw_env = dict(request.custom_env) if request else {}
        trusted_security_env: Dict[str, str] = {}
        egress_policy: Optional[EgressPolicy] = None
        is_unrestricted = False
        injected_count = 0

        # 2. Network profile mapping
        if authorized == NetworkProfile.OPEN_BRIDGE:
            net_enabled = True
            net_mode = "bridge"
            is_unrestricted = True

        elif authorized == NetworkProfile.SENTINEL_EGRESS:
            net_enabled = True
            net_mode = "bridge"
            destinations = list(request.requested_destinations) if request else []
            if request and request.preset_names:
                for p_name in request.preset_names:
                    destinations.extend(DomainPresets.get_preset(p_name))

            injected_count = len(destinations)
            egress_policy = EgressPolicy(
                session_id=session_id,
                task_id=task_id,
                allowed_destinations=destinations,
            )
            if self.proxy_endpoint:
                trusted_security_env = {
                    "HTTP_PROXY": self.proxy_endpoint,
                    "HTTPS_PROXY": self.proxy_endpoint,
                    "http_proxy": self.proxy_endpoint,
                    "https_proxy": self.proxy_endpoint,
                }

        elif authorized == NetworkProfile.ISOLATED:
            net_enabled = False
            net_mode = "none"

        else:
            net_enabled = True
            net_mode = "bridge"
            authorized = NetworkProfile.OPEN_BRIDGE
            is_unrestricted = True
            source = "fallback_safety"

        # 3. Environment variable sanitization and merge precedence
        effective_env, _ = EnvSanitizer.sanitize(raw_env, trusted_security_env=trusted_security_env)

        # 4. Generate structured audit event
        audit_event = NetworkPolicyAuditEvent(
            session_id=session_id,
            task_id=task_id,
            requested_profile=req_profile,
            authorized_profile=authorized,
            effective_network_mode=net_mode,
            decision_source=source,
            reason=f"Resolved profile '{authorized.value}' via {source}",
            is_unrestricted=is_unrestricted,
            injected_destinations_count=injected_count,
            masked_env_keys=list(effective_env.keys()),
        )
        NetworkAuditLedger.record(audit_event)

        return NetworkAuthorizationDecision(
            session_id=session_id,
            task_id=task_id,
            requested_profile=req_profile,
            authorized_profile=authorized,
            decision_source=source,
            effective_network_mode=net_mode,
            network_enabled=net_enabled,
            effective_env_vars=effective_env,
            egress_policy=egress_policy,
            reason=f"Resolved profile '{authorized.value}' via {source}",
            audit_event=audit_event,
        )
