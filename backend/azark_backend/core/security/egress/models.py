"""
AZARK OS — Network Egress Security Contracts & Models (SENTINEL-NX).
Defines policy structures, destination rules, and audit events for controlled egress.
"""

from __future__ import annotations

import ipaddress
from datetime import datetime, timezone
from enum import Enum
from typing import List, Optional, Set
from uuid import UUID, uuid4
from pydantic import BaseModel, Field, field_validator


class EgressAction(str, Enum):
    ALLOW = "allow"
    DENY = "deny"


class EgressProtocol(str, Enum):
    HTTP = "http"
    HTTPS = "https"
    TCP = "tcp"


class NetworkDestinationRule(BaseModel):
    """Explicitly allowed domain and port rule."""
    domain: str
    ports: List[int] = Field(default_factory=lambda: [80, 443])
    allow_subdomains: bool = False
    description: Optional[str] = None

    @field_validator("domain")
    @classmethod
    def validate_domain(cls, v: str) -> str:
        d = v.strip().lower()
        if not d or "/" in d or ":" in d:
            raise ValueError(f"Invalid domain format: '{v}'")
        return d


class EgressPolicy(BaseModel):
    """
    Immutable egress policy attached to a sandbox session.
    Enforces default-deny on all destinations not explicitly allowed.
    """
    policy_id: UUID = Field(default_factory=uuid4)
    session_id: str
    task_id: str
    allowed_destinations: List[NetworkDestinationRule] = Field(default_factory=list)
    block_private_networks: bool = True
    block_cloud_metadata: bool = True
    max_bandwidth_mb: Optional[int] = None
    created_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))

    def is_destination_allowed(self, host: str, port: int) -> bool:
        """Evaluates whether the given host and port match any allowed destination rule."""
        host_clean = host.strip().lower()
        
        # Check against private IPs if configured
        if self.block_private_networks:
            try:
                ip_obj = ipaddress.ip_address(host_clean)
                if (
                    ip_obj.is_private
                    or ip_obj.is_loopback
                    or ip_obj.is_link_local
                    or ip_obj.is_reserved
                ):
                    return False
            except ValueError:
                # Host is a domain name, proceed to domain rule checks
                pass

        # Check metadata endpoint
        if self.block_cloud_metadata and host_clean == "169.254.169.254":
            return False

        for rule in self.allowed_destinations:
            if port not in rule.ports:
                continue
            if rule.domain == host_clean:
                return True
            if rule.allow_subdomains and host_clean.endswith("." + rule.domain):
                return True

        return False


class EgressAuditEvent(BaseModel):
    """Structured audit log emitted for every egress connection attempt."""
    event_id: UUID = Field(default_factory=uuid4)
    timestamp: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))
    session_id: str
    task_id: str
    action: EgressAction
    target_host: str
    target_port: int
    protocol: EgressProtocol
    reason: Optional[str] = None
    client_ip: Optional[str] = None
