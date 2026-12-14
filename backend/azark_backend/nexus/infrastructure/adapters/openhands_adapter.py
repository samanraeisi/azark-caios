"""
AZARK OS — OpenHands SDK Nexus Infrastructure Adapter (Roadmap Phase 5).
Mounts the isolated OpenHandsRuntimeAdapter inside NexusAdapterCatalog with
strict AirLLM-only enforcement, cancellation support, and artifact attribution.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Dict, Optional

from core.agents.adapters.openhands_adapter import (
    OpenHandsRuntimeAdapter,
    assert_airllm_gateway_only,
)
from core.agents.runtime_contract import AgentExecutionMode, AgentTask
from nexus.infrastructure.adapters.base import (
    AdapterExecutionResult,
    AdapterHealthState,
    AdapterHealthStatus,
    BaseNexusAdapter,
)


class OpenHandsNexusAdapter(BaseNexusAdapter):
    adapter_id = "openhands_sdk"
    repo_slug = "All-Hands-AI/OpenHands"
    domain = "engineering"
    requires_policy_gate = True

    def __init__(
        self,
        workspace_root: Optional[str] = None,
        runtime_adapter: Optional[OpenHandsRuntimeAdapter] = None,
        llm_provider: Optional[Any] = None,
        event_bus: Optional[Any] = None,
    ) -> None:
        default_root = str(Path(__file__).resolve().parents[4])
        self.workspace_root = workspace_root or default_root
        self.runtime_adapter = runtime_adapter or OpenHandsRuntimeAdapter(
            workspace_root=self.workspace_root,
            llm_provider=llm_provider,
            event_bus=event_bus,
        )

    async def health_check(self) -> AdapterHealthStatus:
        return AdapterHealthStatus(
            adapter_id=self.adapter_id,
            repo_slug=self.repo_slug,
            domain=self.domain,
            status=AdapterHealthState.READY,
            execution_mode="sandboxed",
            requires_policy_gate=True,
            details=f"OpenHands isolated runtime mounted (AirLLM-only, root={Path(self.workspace_root).name})",
        )

    async def execute(
        self,
        action: str,
        parameters: Optional[Dict[str, Any]] = None,
    ) -> AdapterExecutionResult:
        params = dict(parameters or {})
        try:
            assert_airllm_gateway_only(
                model_hint=params.get("model"),
                provider_endpoint=params.get("provider_endpoint"),
            )
            if action == "start_session":
                task = AgentTask(
                    trace_id=str(params.get("trace_id") or "openhands-trace"),
                    instruction=str(params.get("instruction") or "Inspect workspace"),
                    workspace_dir=str(params.get("workspace_dir") or self.workspace_root),
                    runtime_id="openhands",
                    execution_mode=AgentExecutionMode(params.get("execution_mode", "plan")),
                    permitted_capabilities=list(params.get("permitted_capabilities") or []),
                    metadata=dict(params.get("metadata") or {}),
                )
                session = await self.runtime_adapter.start_session(task)
                return AdapterExecutionResult(
                    success=True,
                    adapter_id=self.adapter_id,
                    output=session.model_dump(mode="json"),
                )

            if action == "run_step":
                res = await self.runtime_adapter.execute_sandbox_step(
                    session_id=str(params["session_id"]),
                    action=str(params["step_action"]),
                    arguments=params.get("arguments"),
                    execution_context=params.get("execution_context"),
                )
                return AdapterExecutionResult(
                    success=True,
                    adapter_id=self.adapter_id,
                    output=res,
                )

            if action == "cancel_session":
                await self.runtime_adapter.cancel_session(
                    session_id=str(params["session_id"]),
                    reason=str(params.get("reason") or "Cancelled by operator"),
                )
                return AdapterExecutionResult(
                    success=True,
                    adapter_id=self.adapter_id,
                    output={"session_id": str(params["session_id"]), "status": "cancelled"},
                )

            if action == "inspect_result":
                result = await self.runtime_adapter.inspect_result(str(params["session_id"]))
                return AdapterExecutionResult(
                    success=result.success,
                    adapter_id=self.adapter_id,
                    output=result.model_dump(mode="json"),
                    artifacts=list(result.modified_files),
                    error=result.error,
                )

            return AdapterExecutionResult(
                success=False,
                adapter_id=self.adapter_id,
                error=f"Unsupported OpenHands action '{action}'.",
            )
        except Exception as exc:
            return AdapterExecutionResult(
                success=False,
                adapter_id=self.adapter_id,
                error=str(exc),
            )
