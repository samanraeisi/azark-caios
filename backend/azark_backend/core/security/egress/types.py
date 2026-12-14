"""
AZARK OS — SENTINEL-PRISM Network Core Types.
"""
from enum import Enum

class NetworkProfile(str, Enum):
    """Supported sandbox network profiles."""
    OPEN_BRIDGE = "open_bridge"
    SENTINEL_EGRESS = "sentinel_egress"
    ISOLATED = "isolated"
