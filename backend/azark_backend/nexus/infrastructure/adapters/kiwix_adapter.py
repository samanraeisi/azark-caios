"""
AZARK OS — Kiwix Offline Knowledge Adapter (Roadmap Phase 3.3).
Wraps local ZIM archive search & readiness checks inside the isolated Nexus adapter boundary.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Dict, Optional

from core.tools.bounded_diagnostic_tools import KiwixSearchTool
from nexus.infrastructure.adapters.base import (
    AdapterExecutionResult,
    AdapterHealthState,
    AdapterHealthStatus,
    BaseNexusAdapter,
)


class KiwixNexusAdapter(BaseNexusAdapter):
    adapter_id = "kiwix_tools"
    repo_slug = "kiwix/kiwix-tools"
    domain = "offline_knowledge"
    requires_policy_gate = False

    def __init__(
        self,
        zim_dir: Optional[Path] = None,
        tool: Optional[KiwixSearchTool] = None,
    ) -> None:
        default_zim = Path(__file__).resolve().parents[5] / "data" / "kiwix_zim"
        self.zim_dir = zim_dir or default_zim
        self.tool = tool or KiwixSearchTool()

    async def health_check(self) -> AdapterHealthStatus:
        zim_files = list(self.zim_dir.glob("*.zim")) if self.zim_dir.exists() else []
        if zim_files:
            return AdapterHealthStatus(
                adapter_id=self.adapter_id,
                repo_slug=self.repo_slug,
                domain=self.domain,
                status=AdapterHealthState.READY,
                execution_mode="live",
                requires_policy_gate=False,
                details=f"{len(zim_files)} offline ZIM archive(s) mounted in {self.zim_dir.name}",
            )
        return AdapterHealthStatus(
            adapter_id=self.adapter_id,
            repo_slug=self.repo_slug,
            domain=self.domain,
            status=AdapterHealthState.DEGRADED,
            execution_mode="fallback",
            requires_policy_gate=False,
            details="No .zim archives mounted in data/kiwix_zim",
        )

    async def execute(
        self,
        action: str,
        parameters: Optional[Dict[str, Any]] = None,
    ) -> AdapterExecutionResult:
        params = parameters or {}
        if action != "search":
            return AdapterExecutionResult(
                success=False,
                adapter_id=self.adapter_id,
                error=f"Unsupported Kiwix action '{action}'. Allowed: ['search']",
            )
        query = str(params.get("query") or "").strip()
        if not query:
            return AdapterExecutionResult(
                success=False,
                adapter_id=self.adapter_id,
                error="Missing required parameter 'query'.",
            )
        res = self.tool.execute(
            query=query,
            archive_filter=params.get("archive_filter"),
            limit=int(params.get("limit", 5)),
        )
        return AdapterExecutionResult(
            success=res.success,
            adapter_id=self.adapter_id,
            output=res.data if isinstance(res.data, dict) else {"raw": res.data},
            error=res.error_message,
        )
