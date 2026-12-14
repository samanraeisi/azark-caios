"""
Shared in-memory and durable network security state manager for AZARK OS.
Provides single source of truth for both FastAPI runtime and Django test interfaces.
"""
from typing import Optional
from core.security.egress.types import NetworkProfile

class NetworkSecurityState:
    system_default_profile: NetworkProfile = NetworkProfile.OPEN_BRIDGE
    active_owner_override: Optional[NetworkProfile] = None

    @classmethod
    def get_effective_profile(cls) -> NetworkProfile:
        return cls.active_owner_override or cls.system_default_profile

    @classmethod
    def set_override(cls, profile: NetworkProfile) -> None:
        cls.active_owner_override = profile

    @classmethod
    def clear_override(cls) -> None:
        cls.active_owner_override = None
