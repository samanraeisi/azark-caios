"""
AZARK OS — Agent Runtime Adapters.
Provides transport and lifecycle bridges for external agent runtimes (OpenCode ACP, OpenHands, etc.).
"""

from core.agents.adapters.opencode_acp_adapter import OpenCodeACPAdapter

__all__ = ["OpenCodeACPAdapter"]
