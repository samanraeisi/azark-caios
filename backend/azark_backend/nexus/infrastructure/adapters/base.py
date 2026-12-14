"""
AZARK OS — Canonical Isolated Nexus Infrastructure Adapter Contract.
All external GitHub project integrations (Browser-Use, OpenCode/OpenHands, Kokoro TTS,
Trading Bridges) must implement BaseNexusAdapter inside nexus/infrastructure/adapters/
so core orchestration remains decoupled, fail-closed, and VRAM-bounded.
"""

from __future__ import annotations

import logging
from abc import ABC, abstractmethod
from datetime import datetime, timezone
from enum import Enum
from typing import Any, Dict, List, Optional

from pydantic import BaseModel, Field

logger = logging.getLogger("AZARK.Nexus.Adapters")


class AdapterHealthState(str, Enum):
    READY = "READY"
    DEGRADED = "DEGRADED"
    UNAVAILABLE = "UNAVAILABLE"


class AdapterHealthStatus(BaseModel):
    """Truthful runtime readiness report for an isolated Nexus adapter."""

    adapter_id: str
    repo_slug: str
    domain: str
    status: AdapterHealthState
    execution_mode: str = "sandboxed"  # live | sandboxed | fallback
    requires_policy_gate: bool = True
    details: str = ""
    checked_at: str = Field(
        default_factory=lambda: datetime.now(timezone.utc).isoformat()
    )


class AdapterExecutionResult(BaseModel):
    """Normalized execution envelope returned by any Nexus adapter."""

    success: bool
    adapter_id: str
    output: Dict[str, Any] = Field(default_factory=dict)
    artifacts: List[str] = Field(default_factory=list)
    error: Optional[str] = None


class BaseNexusAdapter(ABC):
    """
    Abstract base class enforcing isolated lifecycle, health reporting,
    and deterministic cleanup for external GitHub project adapters.
    """

    adapter_id: str = "base_adapter"
    repo_slug: str = "local/internal"
    domain: str = "general"
    requires_policy_gate: bool = True

    @abstractmethod
    async def health_check(self) -> AdapterHealthStatus:
        """Verifies binary, library, and endpoint readiness without side effects."""

    @abstractmethod
    async def execute(
        self,
        action: str,
        parameters: Optional[Dict[str, Any]] = None,
    ) -> AdapterExecutionResult:
        """Executes a bounded domain action inside the adapter boundary."""

    async def shutdown(self) -> None:
        """Releases any held subprocess, browser context, or socket resources."""
        return None


class NexusAdapterCatalog:
    """
    Central catalog of isolated adapters mounted inside NexusGateway.
    Provides live health telemetry for /api/v1/overview and specialized agents.
    """

    def __init__(self) -> None:
        self._adapters: Dict[str, BaseNexusAdapter] = {}

    def register(self, adapter: BaseNexusAdapter) -> None:
        self._adapters[adapter.adapter_id] = adapter
        logger.info(
            f"Mounted isolated Nexus adapter '{adapter.adapter_id}' ({adapter.repo_slug})"
        )

    def get(self, adapter_id: str) -> Optional[BaseNexusAdapter]:
        return self._adapters.get(adapter_id)

    def list_ids(self) -> List[str]:
        return list(self._adapters.keys())

    async def get_health_matrix(self) -> List[Dict[str, Any]]:
        matrix: List[Dict[str, Any]] = []
        for adapter in self._adapters.values():
            try:
                st = await adapter.health_check()
                matrix.append(st.model_dump(mode="json"))
            except Exception as exc:
                matrix.append(
                    AdapterHealthStatus(
                        adapter_id=adapter.adapter_id,
                        repo_slug=adapter.repo_slug,
                        domain=adapter.domain,
                        status=AdapterHealthState.UNAVAILABLE,
                        execution_mode="fallback",
                        requires_policy_gate=adapter.requires_policy_gate,
                        details=str(exc),
                    ).model_dump(mode="json")
                )
        return matrix

    async def shutdown_all(self) -> None:
        for adapter in self._adapters.values():
            try:
                await adapter.shutdown()
            except Exception as exc:
                logger.warning(f"Error shutting down adapter '{adapter.adapter_id}': {exc}")
