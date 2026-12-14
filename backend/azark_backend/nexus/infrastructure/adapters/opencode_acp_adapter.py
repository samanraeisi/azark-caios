"""
AZARK OS — OpenCode + ACP Specialist Worker Adapter (Roadmap Phase 5).
Exposes the replaceable, sandboxed OpenCode ACP runtime inside nexus/infrastructure/adapters/
while enforcing AZARK AirLLM-only Model Gateway compliance and AgentPermissionBridge authorization.
"""

from __future__ import annotations

import shutil
from pathlib import Path
from typing import Any, Dict, Optional

from core.agents.adapters.opencode_acp_adapter import OpenCodeACPAdapter
from core.agents.adapters.openhands_adapter import assert_airllm_gateway_only
from nexus.infrastructure.adapters.base import (
    AdapterExecutionResult,
    AdapterHealthState,
    AdapterHealthStatus,
    BaseNexusAdapter,
)


class OpenCodeNexusAdapter(BaseNexusAdapter):
    adapter_id = "opencode_acp"
    repo_slug = "sst/opencode + agentclientprotocol"
    domain = "engineering"
    requires_policy_gate = True

    def __init__(
        self,
        workspace_root: Optional[str] = None,
        runtime_adapter: Optional[OpenCodeACPAdapter] = None,
        airllm_compliant: bool = True,
    ) -> None:
        default_root = str(Path(__file__).resolve().parents[4])
        self.workspace_root = workspace_root or default_root
        self.runtime_adapter = runtime_adapter
        self.airllm_compliant = airllm_compliant
        self.cli_binary = shutil.which("opencode")

    async def health_check(self) -> AdapterHealthStatus:
        if not self.airllm_compliant:
            return AdapterHealthStatus(
                adapter_id=self.adapter_id,
                repo_slug=self.repo_slug,
                domain=self.domain,
                status=AdapterHealthState.UNAVAILABLE,
                execution_mode="isolated_disabled",
                requires_policy_gate=True,
                details="Isolated/disabled: runtime is not compliant with AirLLM-only Model Gateway policy.",
            )
        mounted = self.runtime_adapter is not None or self.cli_binary is not None
        return AdapterHealthStatus(
            adapter_id=self.adapter_id,
            repo_slug=self.repo_slug,
            domain=self.domain,
            status=AdapterHealthState.READY if mounted else AdapterHealthState.DEGRADED,
            execution_mode="sandboxed",
            requires_policy_gate=True,
            details=(
                f"ACP sandbox bridge mounted (AirLLM-only, cli={'found' if self.cli_binary else 'bridge-only'})"
            ),
        )

    async def execute(
        self,
        action: str,
        parameters: Optional[Dict[str, Any]] = None,
    ) -> AdapterExecutionResult:
        params = parameters or {}
        if not self.airllm_compliant:
            return AdapterExecutionResult(
                success=False,
                adapter_id=self.adapter_id,
                error="AIRLLM-ONLY POLICY BLOCK: OpenCode ACP runtime is isolated/disabled due to non-compliance.",
            )
        try:
            assert_airllm_gateway_only(
                model_hint=params.get("model"),
                provider_endpoint=params.get("provider_endpoint"),
            )
        except PermissionError as exc:
            return AdapterExecutionResult(
                success=False,
                adapter_id=self.adapter_id,
                error=str(exc),
            )

        if self.runtime_adapter is None:
            return AdapterExecutionResult(
                success=False,
                adapter_id=self.adapter_id,
                error="OpenCodeACPAdapter runtime bridge is not attached.",
            )
        if action != "run_task":
            return AdapterExecutionResult(
                success=False,
                adapter_id=self.adapter_id,
                error=f"Unsupported OpenCode ACP action '{action}'.",
            )
        instruction = str(params.get("instruction") or "").strip()
        if not instruction:
            return AdapterExecutionResult(
                success=False,
                adapter_id=self.adapter_id,
                error="Missing required parameter 'instruction'.",
            )
        outcome = await self.runtime_adapter.execute_coding_task(
            task_id=str(params.get("task_id") or "acp-task"),
            instruction=instruction,
        )
        return AdapterExecutionResult(
            success=bool(outcome.get("success", False)),
            adapter_id=self.adapter_id,
            output=outcome if isinstance(outcome, dict) else {"raw": outcome},
            error=outcome.get("error") if isinstance(outcome, dict) else None,
        )
