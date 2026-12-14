"""
Operator Boost (Qwen3.8-27B via AirLLM) Coordinator (AZK-R9).
Manages structured context handoff, Ollama VRAM eviction, exclusive GPU flock leasing
via ResourceGovernor, and untrusted output parsing into ProposedTaskPlan.
"""

from __future__ import annotations

import json
import logging
import time
from typing import Any, Awaitable, Callable, Dict, List, Optional, Tuple

from core.llm.providers.airllm_provider import AirLLMProvider
from core.llm.providers.contracts import InferenceRequest
from core.operator.models import (
    BoostExecutionReport,
    BoostHandoffPackage,
    OperatorTaskRecord,
    ProposedActionStep,
    ProposedTaskPlan,
)
from core.resource_manager.governor import ResourceGovernor

logger = logging.getLogger("AZARK.Operator.BoostCoordinator")

BoostInferenceProvider = Callable[[BoostHandoffPackage], Awaitable[Dict[str, Any]]]


class BoostExecutionCoordinator:
    """
    Coordinates explicit, owner-triggered escalation to the deep 27B AirLLM worker
    while enforcing strict VRAM mutual exclusion and zero direct tool authority.
    """

    def __init__(
        self,
        *,
        resource_governor: Optional[ResourceGovernor] = None,
        deep_provider: Optional[AirLLMProvider] = None,
        boost_provider: Optional[BoostInferenceProvider] = None,
        evict_vram_before_boost: bool = True,
        boost_timeout_seconds: int = 600,
    ):
        self.resource_governor = resource_governor or ResourceGovernor()
        self.deep_provider = deep_provider or AirLLMProvider(timeout=boost_timeout_seconds)
        self._boost_provider = boost_provider
        self.evict_vram_before_boost = evict_vram_before_boost
        self.boost_timeout_seconds = boost_timeout_seconds

    async def get_status(self) -> Dict[str, Any]:
        """Returns hardware readiness, GPU lease state, and AirLLM runtime availability."""
        provider_health = await self.deep_provider.health()
        hw_snapshot = self.resource_governor.get_hardware_snapshot()
        resource_state = self.resource_governor.evaluate_resource_state()
        return {
            "engine": "operator_boost_27b",
            "activation_policy": "manual_owner_only",
            "provider_health": provider_health,
            "resource_state": resource_state.value,
            "hardware": hw_snapshot.model_dump(mode="json"),
        }

    def build_handoff_package(self, record: OperatorTaskRecord) -> BoostHandoffPackage:
        """
        Distills live observation, knowledge retrieval, and Lite diagnosis into a
        token-bounded, read-only handoff package for Operator Boost (27B).
        """
        git_snap: Dict[str, Any] = {}
        ws_entries: List[Dict[str, Any]] = []
        if record.observation:
            git_snap = dict(record.observation.git_status)
            raw_entries = record.observation.workspace_listing.get("entries", [])
            if isinstance(raw_entries, list):
                ws_entries = raw_entries[:40]

        lite_summary = record.validated_plan.summary if record.validated_plan else ""
        hypotheses = (
            list(record.validated_plan.root_cause_hypotheses)
            if record.validated_plan
            else []
        )
        synthesis = (
            record.understanding.synthesis[:1800]
            if record.understanding and record.understanding.synthesis
            else ""
        )
        sources = (
            list(record.understanding.sources[:5])
            if record.understanding and record.understanding.sources
            else []
        )

        return BoostHandoffPackage(
            operator_task_id=record.task_id,
            objective=record.instruction,
            lite_summary=lite_summary,
            root_cause_hypotheses=hypotheses,
            git_snapshot=git_snap,
            workspace_entries=ws_entries,
            knowledge_synthesis=synthesis,
            knowledge_sources=sources,
        )

    def _build_boost_prompt(self, handoff: BoostHandoffPackage) -> Tuple[str, str]:
        system_prompt = (
            "You are RoadMap Operator Boost (Qwen3.8-27B Deep Analytical Engine).\n"
            "You operate in strict read-only advisory mode with ZERO direct shell or tool access.\n"
            "Return strictly valid JSON with keys:\n"
            '{"analysis_summary": str, "findings": [str], "supporting_evidence": [str], '
            '"uncertainties": [str], "recommendations": [str], "confidence_estimate": float, '
            '"proposed_steps": [{"tool_name": str, "arguments": object, "rationale": str}]}\n'
            "Allowed tools ONLY: git_status_inspect, workspace_list_files, bounded_pytest_run, sandbox_read_file, sandbox_propose_patch, sandbox_apply_patch."
        )
        user_prompt = json.dumps(
            {
                "handoff_id": handoff.handoff_id,
                "objective": handoff.objective,
                "lite_summary": handoff.lite_summary,
                "root_cause_hypotheses": handoff.root_cause_hypotheses,
                "git_snapshot": handoff.git_snapshot,
                "workspace_entries": handoff.workspace_entries,
                "knowledge_synthesis": handoff.knowledge_synthesis,
                "knowledge_sources": handoff.knowledge_sources,
                "constraints": handoff.constraints,
            },
            ensure_ascii=False,
        )
        return system_prompt, user_prompt

    async def execute_boost(
        self,
        record: OperatorTaskRecord,
    ) -> Tuple[BoostExecutionReport, ProposedTaskPlan]:
        """
        Acquires an exclusive GPU lease, executes deep 27B synthesis in an isolated process,
        and returns both an audit report and an untrusted ProposedTaskPlan for runtime validation.
        """
        if self.resource_governor.is_gpu_lease_active():
            raise RuntimeError(
                "GPU lease is currently held by another active worker; cannot start Operator Boost."
            )

        handoff = self.build_handoff_package(record)
        start_time = time.perf_counter()

        async with self.resource_governor.acquire_gpu_lease(
            worker_name="OperatorBoost-27B",
            evict_vram=self.evict_vram_before_boost,
        ) as hw_snapshot:
            if self._boost_provider is not None:
                raw_result = await self._boost_provider(handoff)
                provider_name = "injected_boost_provider"
            else:
                health = await self.deep_provider.health()
                if health.get("status") != "healthy":
                    raise RuntimeError(
                        f"AirLLM Boost runtime is unavailable (python_exists={health.get('runtime_python_exists')}, "
                        f"model_exists={health.get('model_path_exists')})."
                    )
                sys_prompt, usr_prompt = self._build_boost_prompt(handoff)
                req = InferenceRequest(
                    prompt=usr_prompt,
                    model="Qwen3.8-27B",
                    system_prompt=sys_prompt,
                    options={
                        "max_input_tokens": handoff.max_input_tokens,
                        "max_new_tokens": handoff.max_new_tokens,
                        "temperature": 0.2,
                    },
                    timeout=self.boost_timeout_seconds,
                    json_mode=True,
                    request_id=handoff.handoff_id,
                )
                resp = await self.deep_provider.generate_unified(req)
                if resp.status != "success":
                    raise RuntimeError(resp.error or "AirLLM Boost worker returned an error.")
                raw_result = self._parse_model_output(resp.text)
                provider_name = resp.provider

        elapsed_ms = round((time.perf_counter() - start_time) * 1000.0, 3)

        analysis_summary = str(raw_result.get("analysis_summary") or handoff.lite_summary or "Deep analysis completed.")
        findings = [str(x) for x in raw_result.get("findings", []) if x]
        supporting_evidence = [str(x) for x in raw_result.get("supporting_evidence", []) if x]
        uncertainties = [str(x) for x in raw_result.get("uncertainties", []) if x]
        recommendations = [str(x) for x in raw_result.get("recommendations", []) if x]

        raw_conf = raw_result.get("confidence_estimate", 0.75)
        try:
            confidence = max(0.0, min(1.0, float(raw_conf)))
        except (TypeError, ValueError):
            confidence = 0.75

        raw_steps = raw_result.get("proposed_steps", [])
        parsed_steps: List[ProposedActionStep] = []
        if isinstance(raw_steps, list):
            for item in raw_steps:
                if isinstance(item, dict) and item.get("tool_name"):
                    parsed_steps.append(
                        ProposedActionStep(
                            tool_name=str(item["tool_name"]),
                            arguments=item.get("arguments") if isinstance(item.get("arguments"), dict) else {},
                            rationale=str(item.get("rationale", "")),
                        )
                    )

        report = BoostExecutionReport(
            engine="operator_boost_27b",
            provider_used=provider_name,
            handoff_package=handoff,
            hardware_snapshot=hw_snapshot.model_dump(mode="json"),
            analysis_summary=analysis_summary,
            findings=findings,
            supporting_evidence=supporting_evidence,
            uncertainties=uncertainties,
            recommendations=recommendations,
            confidence_estimate=confidence,
            latency_ms=elapsed_ms,
        )

        proposed_plan = ProposedTaskPlan(
            summary=analysis_summary,
            root_cause_hypotheses=findings or handoff.root_cause_hypotheses,
            proposed_steps=parsed_steps,
            verification_notes="Verify Boost deep analysis findings and any policy-approved diagnostic step.",
            suggest_boost=False,
            boost_reason=None,
        )

        return report, proposed_plan

    def _parse_model_output(self, raw_text: str) -> Dict[str, Any]:
        """Parses structured JSON output from the 27B worker, degrading safely to prose summary."""
        cleaned = raw_text.strip()
        if cleaned.startswith("```"):
            lines = [ln for ln in cleaned.splitlines() if not ln.strip().startswith("```")]
            cleaned = "\n".join(lines).strip()
        try:
            data = json.loads(cleaned)
            if isinstance(data, dict):
                return data
        except json.JSONDecodeError:
            pass
        return {
            "analysis_summary": cleaned[:3000],
            "findings": [],
            "supporting_evidence": [],
            "uncertainties": ["Model returned unstructured prose instead of strict JSON schema."],
            "recommendations": [],
            "confidence_estimate": 0.65,
            "proposed_steps": [],
        }
