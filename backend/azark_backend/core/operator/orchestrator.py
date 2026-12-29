"""
Unified RoadMap Operator Lite & Boost Orchestrator (AZK-R8 / AZK-R9).
Implements the bounded operational loop:
    OBSERVE -> UNDERSTAND -> DIAGNOSE -> VERIFY
using Operator Lite (qwen2.5-coder:3b) by default, with explicit owner-triggered
escalation to Operator Boost (Qwen3.8-27B via AirLLM) under fail-closed PolicyGate enforcement.
"""

from __future__ import annotations

import asyncio
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
import json
import logging
import os
import re
from typing import Any, Awaitable, Callable, Dict, List, Optional
from uuid import uuid4

import httpx

from core.agents.runtime_contract import AgentPermissionRequest
from core.llm.providers.ollama import default_fast_model
from core.memory.context_resolver import ContextDepth, UnifiedContextResolver
from core.memory.graph_sync import GraphMemorySync
from core.memory.rag_pipeline import OfflineRAGPipeline
from core.operator.boost_coordinator import BoostExecutionCoordinator
from core.operator.dag_dispatcher import MultiAgentDagDispatcher
from core.operator.fast_path import try_fast_path
from core.operator.pydantic_planner import (
    PydanticOperatorPlanner,
    check_policy_guard,
)
from core.operator.decision_engine import (
    AgentHarnessMiddleware,
    DecisionEngineError,
    get_default_harness_middleware,
)
from core.operator.journal import OperatorTaskJournal
from core.operator.models import (
    BoostRecommendation,
    KnowledgeUnderstanding,
    ObservationSnapshot,
    OperatorTaskRecord,
    OperatorTaskState,
    ProposedActionStep,
    ProposedTaskPlan,
    TERMINAL_OPERATOR_STATES,
    ValidatedActionStep,
    ValidatedTaskPlan,
    VerificationReport,
)
from core.security.execution_context import (
    RESERVED_AUTH_FIELDS,
    TrustedExecutionContext,
)
from core.security.policy_gate import ApprovalStatus, PolicyGate
from core.tools.registry import ToolRegistry
from core.tools.schemas import RiskLevel

logger = logging.getLogger("AZARK.Operator.Lite")

ALLOWED_MVP_CAPABILITIES = frozenset(
    {
        "git_status_inspect",
        "workspace_list_files",
        "kiwix_search",
        "bounded_pytest_run",
        "sandbox_read_file",
        "sandbox_propose_patch",
        "sandbox_apply_patch",
        "atlas_profile_dataset",
        "atlas_run_experiment",
        "atlas_summarize_artifact",
    }
)

DiagnosisProvider = Callable[
    [str, ObservationSnapshot, KnowledgeUnderstanding],
    Awaitable[ProposedTaskPlan],
]


class RoadMapOperator:
    """
    Single personal AI Operator orchestrating bounded local observation,
    offline RAG synthesis, fail-closed diagnosis, manual Boost escalation, and verification.
    """

    def __init__(
        self,
        *,
        tool_registry: ToolRegistry,
        policy_gate: PolicyGate,
        journal: OperatorTaskJournal,
        rag_pipeline: Optional[OfflineRAGPipeline] = None,
        boost_coordinator: Optional[BoostExecutionCoordinator] = None,
        ollama_url: str = "http://localhost:11434",
        lite_model: Optional[str] = None,
        llm_provider: Optional[Any] = None,
        diagnosis_provider: Optional[DiagnosisProvider] = None,
        harness_middleware: Optional[AgentHarnessMiddleware] = None,
        enable_system_one_harness: Optional[bool] = None,
    ):
        resolved_lite_model = (
            lite_model
            or os.getenv("AZARK_OPERATOR_MODEL", "").strip()
            or default_fast_model()
        )
        self.ollama_url = ollama_url.rstrip("/")
        self.lite_model = resolved_lite_model
        self.tool_registry = tool_registry
        self.policy_gate = policy_gate
        self.journal = journal
        self.rag_pipeline = rag_pipeline or OfflineRAGPipeline(
            llm_provider=llm_provider,
            gen_model=self.lite_model,
        )
        self.graph_sync = GraphMemorySync()
        self.context_resolver = UnifiedContextResolver(
            kb=self.rag_pipeline.kb,
            graph_sync=self.graph_sync,
        )
        self.dag_dispatcher = MultiAgentDagDispatcher(
            tool_registry=tool_registry,
            graph_sync=self.graph_sync,
        )
        self.llm_provider = llm_provider
        self.pydantic_planner = PydanticOperatorPlanner(
            tool_registry=tool_registry,
            ollama_url=self.ollama_url,
            model_name=self.lite_model,
        )
        self.boost_coordinator = boost_coordinator or BoostExecutionCoordinator()
        self._in_flight_boost_tasks: set[str] = set()
        self._diagnosis_provider = diagnosis_provider
        self.harness_middleware = harness_middleware or get_default_harness_middleware()
        self.enable_system_one_harness = (
            enable_system_one_harness
            if enable_system_one_harness is not None
            else (diagnosis_provider is None)
        )

    async def submit_task(
        self,
        *,
        instruction: str,
        session_id: str = "operator-lite-session",
        require_verification: bool = True,
    ) -> OperatorTaskRecord:
        """Creates a durable task record and executes the MVP cycle up to completion or approval pause."""
        cleaned_instruction = instruction.strip()
        if not cleaned_instruction:
            raise ValueError("Instruction must not be empty.")

        record = OperatorTaskRecord(
            session_id=session_id,
            instruction=cleaned_instruction,
            engine="operator_lite_3b",
            state=OperatorTaskState.RECEIVED,
            require_verification=require_verification,
        )
        fast_path_result = try_fast_path(cleaned_instruction)
        if fast_path_result is not None:
            record.engine = "operator_fast_path"
            record.state = OperatorTaskState.COMPLETED
            record.final_response = fast_path_result.output
            record.step_execution_output = {
                "fast_path": fast_path_result.fast_path,
                "latency_ms": fast_path_result.latency_ms,
                "intent": fast_path_result.intent,
                "read_only": fast_path_result.read_only,
            }
            await self.journal.save(record)
            return record

        await self.journal.save(record)
        return await self._execute_mvp_pipeline(record)

    def _emit_live_progress(self, record: OperatorTaskRecord, stage: str, detail: str) -> None:
        """Broadcasts real-time execution steps to Command Center over WebSocket."""
        try:
            from datetime import datetime, timezone
            from core.communication.ws_manager import ws_manager

            ws_manager.broadcast_sync(
                {
                    "eventId": str(uuid4()),
                    "eventType": "operator.task.progress",
                    "schemaVersion": "1.0",
                    "occurredAt": datetime.now(timezone.utc).isoformat(),
                    "source": "operator.orchestrator",
                    "payload": {
                        "task_id": record.task_id,
                        "session_id": record.session_id,
                        "stage": stage,
                        "detail": detail,
                    },
                }
            )
        except Exception:
            pass

    async def _execute_mvp_pipeline(self, record: OperatorTaskRecord) -> OperatorTaskRecord:
        try:
            # Stage 1 & 2: Run OBSERVE and UNDERSTAND concurrently off the event loop
            record.state = OperatorTaskState.OBSERVING
            self._emit_live_progress(record, 'OBSERVE', 'Workspace snapshot: inspecting Git HEAD & directory tree...')
            await self.journal.save(record)

            # English-native pipeline: no automated translation/rewrite layer.
            # The instruction flows verbatim into grounding and planning; the
            # planner system prompt enforces deterministic English output and
            # English tool arguments. Language is recorded as metadata only.
            ai_instruction = record.instruction
            record.original_language = (
                "fa"
                if re.search(r"[\u0600-\u06FF]", record.instruction or "")
                else "en"
            )
            await self.journal.save(record)

            blocked_reason = (
                check_policy_guard(record.instruction)
                if self._diagnosis_provider is None
                else None
            )

            if blocked_reason is not None:
                observation = await asyncio.to_thread(self._run_observe_stage)
                understanding = KnowledgeUnderstanding(
                    retrieval_status="none",
                    model_used=self.lite_model,
                    synthesis="Blocked deterministically by policy guard before knowledge retrieval.",
                    sources=[],
                )
            else:
                record.state = OperatorTaskState.UNDERSTANDING
                self._emit_live_progress(record, 'UNDERSTAND', 'L1 context grounding (RAG + AST)...')
                observation, understanding = await asyncio.gather(
                    asyncio.to_thread(self._run_observe_stage),
                    self._run_understand_stage(ai_instruction),
                )

            record.observation = observation
            record.understanding = understanding

            # Stage 3: DIAGNOSE (untrusted model proposal -> runtime-authoritative validated plan)
            record.state = OperatorTaskState.DIAGNOSING
            self._emit_live_progress(record, 'DIAGNOSE', f'Planning fail-closed tool dispatch via {self.lite_model}...')
            await self.journal.save(record)
            proposed_plan = await self._generate_proposed_plan(
                ai_instruction,
                observation,
                understanding,
                raw_instruction=record.instruction,
                record=record,
            )
            validated_plan = self._validate_plan(proposed_plan)

            # Phase 6 System-1 AgentHarnessMiddleware (Hooks 2 & 3 — advisory boost + fail-closed guard)
            if self.enable_system_one_harness and self.harness_middleware is not None:
                if not proposed_plan.suggest_boost and blocked_reason is None:
                    try:
                        tier_decision = await self.harness_middleware.decide_model_tier(
                            record.instruction
                        )
                        if tier_decision.selected == "D3_DEEP_27B" or tier_decision.should_escalate:
                            proposed_plan.suggest_boost = True
                            proposed_plan.boost_reason = (
                                f"System-1 ({tier_decision.model}) routed to {tier_decision.selected} "
                                f"(conf={tier_decision.confidence:.2f}, margin={tier_decision.margin:.2f}, "
                                f"{tier_decision.latency_ms}ms)."
                            )
                            self._emit_live_progress(
                                record,
                                "SYSTEM1_ROUTE",
                                f"System-1 escalation advisory: 27B Boost recommended ({tier_decision.selected}, conf={tier_decision.confidence:.2f}).",
                            )
                    except DecisionEngineError as s1_exc:
                        logger.warning("System-1 Hook 2 (tier routing) skipped: %s", s1_exc)

                if validated_plan.approved_steps:
                    guarded_steps: List[ValidatedActionStep] = []
                    extra_rejections = list(validated_plan.rejected_proposals)
                    for step in validated_plan.approved_steps:
                        try:
                            guard = await self.harness_middleware.guard_tool_call(
                                user_instruction=record.instruction,
                                tool_name=step.tool_name,
                                tool_arguments=step.arguments,
                            )
                            if guard.recommended_action == "block_injection":
                                extra_rejections.append(
                                    {
                                        "tool_name": step.tool_name,
                                        "reason": (
                                            "Blocked fail-closed by System-1 prompt-injection guard "
                                            f"(p_inj={guard.is_prompt_injection.probability_yes:.3f})."
                                        ),
                                    }
                                )
                                self._emit_live_progress(
                                    record,
                                    "SYSTEM1_GUARD",
                                    f"Fail-closed policy breach: blocked tool '{step.tool_name}' (prompt-injection p={guard.is_prompt_injection.probability_yes:.2f}).",
                                )
                                continue
                            if guard.recommended_action == "require_approval":
                                step = step.model_copy(
                                    update={
                                        "requires_human_approval": True,
                                        "rationale": (
                                            f"{step.rationale} [System-1 risk gate: "
                                            f"p_destr={guard.is_destructive.probability_yes:.3f}]"
                                        ),
                                    }
                                )
                        except DecisionEngineError as s1_exc:
                            logger.warning(
                                "System-1 Hook 3 guard unavailable for '%s' (PolicyGate remains enforced): %s",
                                step.tool_name,
                                s1_exc,
                            )
                        guarded_steps.append(step)

                    validated_plan = validated_plan.model_copy(
                        update={
                            "approved_steps": guarded_steps,
                            "rejected_proposals": extra_rejections,
                        }
                    )

            record.validated_plan = validated_plan

            if proposed_plan.suggest_boost:
                record.boost_recommendation = BoostRecommendation(
                    recommended=True,
                    target_engine="operator_boost_27b",
                    reason=proposed_plan.boost_reason
                    or "Complex multi-constraint diagnosis may benefit from manual Operator Boost (27B).",
                    requires_explicit_owner_activation=True,
                )

            return await self._dispatch_validated_plan(record, validated_plan)

        except Exception as exc:
            logger.error(f"RoadMapOperator failed on task '{record.task_id}': {exc}")
            record.state = OperatorTaskState.FAILED
            record.error_message = str(exc)
            await self.journal.save(record)
            return record

    async def _dispatch_validated_plan(
        self,
        record: OperatorTaskRecord,
        validated_plan: ValidatedTaskPlan,
    ) -> OperatorTaskRecord:
        """
        Dispatches topological waves across specialized agents, persists live DAG nodes
        to Neo4j, enforces PolicyGate pause for MEDIUM+ steps, and runs verification.
        """
        step_outputs: Dict[str, Any] = dict(record.step_execution_output or {})
        if not validated_plan.approved_steps:
            record.step_execution_output = step_outputs or None
            return await self._finalize_with_verification(record)

        _, paused_step, failure_reason = await self.dag_dispatcher.dispatch_plan(
            task_id=record.task_id,
            goal=record.instruction,
            plan=validated_plan,
            step_outputs=step_outputs,
            progress_cb=lambda stage, detail: self._emit_live_progress(record, stage, detail),
        )

        if paused_step is not None:
            req_id = f"op-req-{uuid4().hex[:12]}"
            perm_req = AgentPermissionRequest(
                session_id=record.session_id,
                transport_request_id=req_id,
                tool_call_id=paused_step.step_id,
                tool_name=paused_step.tool_name,
                tool_title=f"Operator gated action: {paused_step.tool_name}",
                tool_kind="operator_sandbox_action",
                tool_arguments=dict(paused_step.arguments),
                metadata={
                    "task_id": record.task_id,
                    "rationale": paused_step.rationale,
                    "engine": record.engine,
                },
            )
            await self.policy_gate.store.add_request(perm_req, task_id=record.task_id)
            await self.policy_gate.emit_approval_event(
                "security.approval_required",
                {
                    "request_id": req_id,
                    "task_id": record.task_id,
                    "tool_name": paused_step.tool_name,
                    "risk_level": paused_step.risk_level,
                },
            )
            record.step_execution_output = step_outputs or None
            record.pending_approval_id = req_id
            record.pending_step = paused_step
            record.state = OperatorTaskState.PAUSED_FOR_APPROVAL
            await self.journal.save(record)
            return record

        if failure_reason is not None:
            record.step_execution_output = step_outputs
            record.state = OperatorTaskState.FAILED
            record.error_message = failure_reason
            await self.journal.save(record)
            return record

        record.step_execution_output = step_outputs or None
        return await self._finalize_with_verification(record)

    async def escalate_to_boost(self, task_id: str) -> OperatorTaskRecord:
        """
        Explicit owner-triggered escalation to Operator Boost (Qwen3.8-27B via AirLLM).
        Never runs automatically. Deep worker output still undergoes _validate_plan()
        and PolicyGate enforcement.
        """
        record = await self.journal.get_task(task_id)
        if record is None:
            raise KeyError(f"Operator task '{task_id}' not found.")

        if record.state == OperatorTaskState.CANCELLED:
            raise ValueError(f"Cancelled task '{task_id}' cannot be escalated to Operator Boost.")

        if record.state == OperatorTaskState.PAUSED_FOR_APPROVAL:
            raise ValueError(
                f"Task '{task_id}' has a pending PolicyGate approval ('{record.pending_approval_id}'); "
                "resolve or cancel it before escalating to Operator Boost."
            )

        if task_id in self._in_flight_boost_tasks:
            raise ValueError(
                f"Operator Boost is already running for task '{task_id}'."
            )

        self._in_flight_boost_tasks.add(task_id)
        try:
            # Ensure live observation exists if task was interrupted early
            if record.observation is None:
                record.observation = await asyncio.to_thread(self._run_observe_stage)

            record.state = OperatorTaskState.DIAGNOSING
            record.error_message = None
            await self.journal.save(record)

            try:
                boost_report, proposed_plan = await self.boost_coordinator.execute_boost(record)
                record.engine = "operator_boost_27b"
                record.boost_report = boost_report
                validated_plan = self._validate_plan(proposed_plan)
                record.validated_plan = validated_plan

                try:
                    from core.communication.ws_manager import ws_manager

                    ws_manager.broadcast_sync(
                        {
                            "eventId": str(uuid4()),
                            "eventType": "operator.task.boost_completed",
                            "schemaVersion": "1.0",
                            "occurredAt": boost_report.executed_at.isoformat(),
                            "source": "operator.boost_coordinator",
                            "payload": {
                                "task_id": record.task_id,
                                "boost_run_id": boost_report.boost_run_id,
                                "provider_used": boost_report.provider_used,
                                "confidence_estimate": boost_report.confidence_estimate,
                                "latency_ms": boost_report.latency_ms,
                            },
                        }
                    )
                except Exception:
                    pass

                return await self._dispatch_validated_plan(record, validated_plan)
            except Exception as exc:
                logger.error(f"Operator Boost escalation failed for task '{task_id}': {exc}")
                record.state = OperatorTaskState.FAILED
                record.error_message = f"Operator Boost failed: {exc}"
                await self.journal.save(record)
                return record
        finally:
            self._in_flight_boost_tasks.discard(task_id)

    def _run_observe_stage(self) -> ObservationSnapshot:
        """Executes read-only observation tools concurrently without requiring elevated grants."""
        errors: List[str] = []
        git_data: Dict[str, Any] = {}
        ws_data: Dict[str, Any] = {}
        registered = set(self.tool_registry.list_tools())
        has_git = "git_status_inspect" in registered
        has_ws = "workspace_list_files" in registered

        git_res = None
        ws_res = None
        if has_git and has_ws:
            with ThreadPoolExecutor(max_workers=2) as pool:
                fut_git = pool.submit(self.tool_registry.execute_tool, "git_status_inspect")
                fut_ws = pool.submit(self.tool_registry.execute_tool, "workspace_list_files")
                git_res = fut_git.result()
                ws_res = fut_ws.result()
        else:
            if has_git:
                git_res = self.tool_registry.execute_tool("git_status_inspect")
            if has_ws:
                ws_res = self.tool_registry.execute_tool("workspace_list_files")

        if has_git and git_res is not None:
            if git_res.success and isinstance(git_res.data, dict):
                git_data = git_res.data
            else:
                errors.append(git_res.error_message or "git_status_inspect failed")
        else:
            errors.append("git_status_inspect not registered")

        if has_ws and ws_res is not None:
            if ws_res.success and isinstance(ws_res.data, dict):
                ws_data = ws_res.data
            else:
                errors.append(ws_res.error_message or "workspace_list_files failed")
        else:
            errors.append("workspace_list_files not registered")

        return ObservationSnapshot(
            git_status=git_data,
            workspace_listing=ws_data,
            errors=errors,
        )

    async def _run_understand_stage(self, instruction: str) -> KnowledgeUnderstanding:
        """Resolves progressive L1 context across Qdrant, Kiwix, and Code AST with Provenance."""
        try:
            resolved = await self.context_resolver.resolve(
                instruction,
                depth=ContextDepth.L1,
                limit=3,
            )
            sources = [
                {
                    "source": item.source_id,
                    "title": item.title,
                    "tier": item.source_tier,
                    "score": item.score,
                }
                for item in resolved.items
            ]
            if resolved.retrieval_status == "grounded" and resolved.l1_context_block:
                return KnowledgeUnderstanding(
                    retrieval_status="grounded",
                    model_used=self.lite_model,
                    synthesis=resolved.l1_context_block,
                    sources=sources,
                )

            rag_out = await self.rag_pipeline.answer_query(instruction, limit=3)
            return KnowledgeUnderstanding(
                retrieval_status=rag_out.get("retrieval_status", "none"),
                model_used=rag_out.get("model_used", self.lite_model),
                synthesis=rag_out.get("answer", ""),
                sources=rag_out.get("sources", []),
            )
        except Exception as exc:
            logger.warning(f"Understand stage degraded gracefully: {exc}")
            return KnowledgeUnderstanding(
                retrieval_status="failed",
                model_used=self.lite_model,
                synthesis="Local knowledge retrieval unavailable; proceeding with live observation only.",
                sources=[],
            )

    async def _generate_proposed_plan(
        self,
        instruction: str,
        observation: ObservationSnapshot,
        understanding: KnowledgeUnderstanding,
        raw_instruction: Optional[str] = None,
        record: Optional[OperatorTaskRecord] = None,
    ) -> ProposedTaskPlan:
        """Obtains a structured ProposedTaskPlan from an injected provider or PydanticAI native tool-calling planner."""
        if self._diagnosis_provider is not None:
            return await self._diagnosis_provider(instruction, observation, understanding)

        guard_input = f"{raw_instruction or ''}\n{instruction}".strip()
        blocked_reason = check_policy_guard(guard_input)
        if blocked_reason is not None:
            return ProposedTaskPlan(
                summary=(
                    "Blocked by the AZARK OS deterministic security boundary: "
                    f"{blocked_reason}"
                ),
                root_cause_hypotheses=[blocked_reason],
                proposed_steps=[],
                verification_notes="Blocked deterministically before LLM planning.",
                suggest_boost=False,
                boost_reason=None,
            )

        try:
            planner_result = await self.pydantic_planner.plan(
                instruction=instruction,
                raw_instruction=raw_instruction,
                observation=observation,
                understanding=understanding,
            )
            if record is not None and planner_result.executed_read_tools:
                existing = dict(record.step_execution_output or {})
                existing.update(planner_result.executed_read_tools)
                record.step_execution_output = existing
            return planner_result.plan
        except Exception as exc:
            logger.warning("PydanticOperatorPlanner unavailable, using deterministic fallback: %s", exc)
            return self._deterministic_fallback_plan(instruction, observation, understanding)

    def _deterministic_fallback_plan(
        self,
        instruction: str,
        observation: ObservationSnapshot,
        understanding: KnowledgeUnderstanding,
    ) -> ProposedTaskPlan:
        """Deterministic, zero-hallucination fallback when local LLM JSON generation is offline."""
        lower_inst = instruction.lower()
        steps: List[ProposedActionStep] = []
        # Minimal safe read-only fallback when local Ollama is offline
        if any(k in lower_inst for k in ("git status", "وضعیت گیت")) and "git_status_inspect" in self.tool_registry.list_tools():
            steps.append(
                ProposedActionStep(
                    tool_name="git_status_inspect",
                    arguments={},
                    rationale="Offline fallback read-only git inspection.",
                )
            )

        suggest_boost = any(
            kw in lower_inst
            for kw in ("deep architecture", "27b", "boost", "معماری عمیق", "تحلیل جامع")
        )
        branch = observation.git_status.get("branch", "unknown")
        commit = observation.git_status.get("head_commit", "unknown")
        is_clean = observation.git_status.get("is_clean", True)

        is_capabilities_ask = bool(
            re.search(
                r"\b(who are you|capabilities|what can you do|your features)\b",
                lower_inst,
            )
        ) or any(kw in lower_inst for kw in ("قابلیت", "کارهایی", "می تونی", "میتونی", "چیکار"))
        is_greeting = bool(
            re.search(
                r"\b(hi|hello|hey|how are you|can you hear me|you there|good morning|good evening)\b",
                lower_inst,
            )
        ) or any(kw in lower_inst for kw in ("سلام", "حالت", "چطوری", "خوبی", "صدامو", "صدای منو"))

        if is_capabilities_ask:
            summary_text = (
                f"AZARK OS is active on branch {branch}. I can inspect your repository and code, "
                "propose PolicyGate-guarded patches, run targeted pytest suites, and escalate to the 27B Boost engine on demand."
            )
        elif is_greeting:
            summary_text = (
                f"I'm online and hearing you clearly. AZARK OS is running smoothly on branch {branch}. What would you like me to handle?"
            )
        else:
            summary_text = (
                f"Inspected repository on branch '{branch}' @ {commit} "
                f"(clean={is_clean}, retrieval={understanding.retrieval_status})."
            )

        return ProposedTaskPlan(
            summary=summary_text,
            root_cause_hypotheses=[
                "Evaluated live Git working tree and local knowledge base under fail-closed MVP policy."
            ],
            proposed_steps=steps,
            verification_notes="Verify live Git telemetry and any approved diagnostic test output.",
            suggest_boost=suggest_boost,
            boost_reason=(
                "Instruction explicitly requested deep multi-constraint analysis suitable for manual Operator Boost."
                if suggest_boost
                else None
            ),
        )

    def _validate_plan(self, proposed: ProposedTaskPlan) -> ValidatedTaskPlan:
        """
        Strips untrusted authorization fields, enforces capability allowlist, and binds
        each step to its registered ToolContract.
        """
        approved_steps: List[ValidatedActionStep] = []
        rejected_proposals: List[Dict[str, Any]] = []
        registered_tools = set(self.tool_registry.list_tools())

        for raw_step in proposed.proposed_steps:
            tool_name = raw_step.tool_name.strip()
            if tool_name not in ALLOWED_MVP_CAPABILITIES:
                rejected_proposals.append(
                    {
                        "tool_name": tool_name,
                        "reason": "Capability is outside allowed MVP diagnostic allowlist.",
                    }
                )
                continue

            if tool_name not in registered_tools:
                rejected_proposals.append(
                    {
                        "tool_name": tool_name,
                        "reason": "Tool is not registered in active ToolRegistry.",
                    }
                )
                continue

            clean_args = {
                k: v for k, v in raw_step.arguments.items() if k not in RESERVED_AUTH_FIELDS
            }
            if tool_name == "git_status_inspect":
                clean_args = {}

            tool_obj = self.tool_registry.get_tool(tool_name)
            contract = tool_obj.contract
            requires_approval = contract.requires_human_approval or contract.risk_level in (
                RiskLevel.MEDIUM,
                RiskLevel.HIGH,
                RiskLevel.CRITICAL,
            )

            approved_steps.append(
                ValidatedActionStep(
                    tool_name=tool_name,
                    arguments=clean_args,
                    rationale=raw_step.rationale,
                    risk_level=contract.risk_level.value,
                    requires_human_approval=requires_approval,
                )
            )

        return ValidatedTaskPlan(
            summary=proposed.summary,
            root_cause_hypotheses=list(proposed.root_cause_hypotheses),
            approved_steps=approved_steps,
            rejected_proposals=rejected_proposals,
            verification_notes=proposed.verification_notes,
        )

    async def resume_task(self, task_id: str) -> OperatorTaskRecord:
        """
        Resumes a PAUSED_FOR_APPROVAL task after inspecting the authoritative decision
        in PolicyGate. Never bypasses TrustedExecutionContext.
        """
        record = await self.journal.get_task(task_id)
        if record is None:
            raise KeyError(f"Operator task '{task_id}' not found.")

        if record.state != OperatorTaskState.PAUSED_FOR_APPROVAL:
            raise ValueError(
                f"Task '{task_id}' cannot be resumed from state '{record.state.value}'."
            )

        if not record.pending_approval_id or not record.pending_step:
            record.state = OperatorTaskState.FAILED
            record.error_message = "Corrupted approval checkpoint: missing pending_approval_id or step."
            await self.journal.save(record)
            return record

        stored_req = await self.policy_gate.store.get_request(record.pending_approval_id)
        if stored_req is None:
            record.state = OperatorTaskState.FAILED
            record.error_message = (
                f"Pending approval request '{record.pending_approval_id}' not found in PolicyGate store."
            )
            await self.journal.save(record)
            return record

        if stored_req.status == ApprovalStatus.PENDING:
            return record

        if stored_req.status != ApprovalStatus.APPROVED or not stored_req.issued_grant_id:
            record.state = OperatorTaskState.FAILED
            record.error_message = (
                f"Diagnostic action denied or expired (PolicyGate status: {stored_req.status.value})."
            )
            record.pending_approval_id = None
            await self.journal.save(record)
            return record

        step = record.pending_step
        ctx = TrustedExecutionContext(
            task_id=record.task_id,
            action_id=stored_req.request_id,
            tool_name=step.tool_name,
            action_fingerprint=stored_req.action_fingerprint,
            approval_grant_id=stored_req.issued_grant_id,
            registry=self.policy_gate.registry,
        )

        exec_res = await asyncio.to_thread(
            self.tool_registry.execute_tool,
            step.tool_name,
            execution_context=ctx,
            **step.arguments,
        )
        existing_outputs = dict(record.step_execution_output or {})
        existing_outputs[step.tool_name] = {
            "success": exec_res.success,
            "evidence": exec_res.evidence,
            "data": exec_res.data,
            "error_message": exec_res.error_message,
        }
        record.step_execution_output = existing_outputs
        record.pending_approval_id = None
        record.pending_step = None

        patch_sha = (
            exec_res.data.get("patch_sha256")
            if isinstance(exec_res.data, dict)
            else None
        )
        await self.graph_sync.update_step_status(
            step.step_id,
            "COMPLETED" if exec_res.success else "FAILED",
            patch_sha256=patch_sha,
        )

        if not exec_res.success:
            record.state = OperatorTaskState.FAILED
            record.error_message = exec_res.error_message or f"Tool '{step.tool_name}' failed."
            await self.journal.save(record)
            return record

        if record.validated_plan is not None:
            return await self._dispatch_validated_plan(record, record.validated_plan)

        return await self._finalize_with_verification(record)

    async def cancel_task(self, task_id: str, reason: str = "Cancelled by operator") -> OperatorTaskRecord:
        """Safely cancels an active or paused task and revokes any unconsumed grant."""
        record = await self.journal.get_task(task_id)
        if record is None:
            raise KeyError(f"Operator task '{task_id}' not found.")

        if record.state in TERMINAL_OPERATOR_STATES:
            return record

        if record.pending_approval_id:
            stored_req = await self.policy_gate.store.get_request(record.pending_approval_id)
            if stored_req and stored_req.issued_grant_id:
                self.policy_gate.registry.revoke_grant(
                    stored_req.issued_grant_id,
                    reason=f"Task '{task_id}' cancelled",
                )
            record.pending_approval_id = None

        record.state = OperatorTaskState.CANCELLED
        record.error_message = reason
        await self.journal.save(record)
        return record

    async def retry_task(self, task_id: str) -> OperatorTaskRecord:
        """
        Safely retries a terminal task by creating a brand-new task record linked via retry_of_task_id.
        Never reuses prior approval grants or mutates the original terminal audit trail.
        """
        original = await self.journal.get_task(task_id)
        if original is None:
            raise KeyError(f"Operator task '{task_id}' not found.")
        if original.state not in TERMINAL_OPERATOR_STATES:
            raise ValueError(
                f"Task '{task_id}' is in state '{original.state.value}' and cannot be retried until terminal."
            )

        retried = await self.submit_task(
            instruction=original.instruction,
            session_id=original.session_id,
            require_verification=original.require_verification,
        )
        retried.retry_of_task_id = original.task_id
        await self.journal.save(retried)
        return retried

    @staticmethod
    def _backfill_observation_from_steps(
        record: OperatorTaskRecord,
    ) -> ObservationSnapshot:
        """Captures observation evidence from successful read-only steps.

        The OBSERVE stage normally fills ``record.observation`` first, but a
        resumed/re-run record (or a runtime without git_status_inspect
        registered) can reach verification with an empty/missing snapshot
        even though read-only diagnostic steps executed successfully. Any
        successful step payload is real observation evidence, so backfill
        the corresponding snapshot fields instead of discarding it. Failed
        steps never backfill: the verification gate below still fails them.
        """
        observation = record.observation or ObservationSnapshot()
        outputs = record.step_execution_output or {}
        git_step = outputs.get("git_status_inspect")
        if not observation.git_status and isinstance(git_step, dict) and git_step.get("success"):
            git_data = git_step.get("data")
            if isinstance(git_data, dict) and git_data:
                observation.git_status = dict(git_data)
        ws_step = outputs.get("workspace_list_files")
        if not observation.workspace_listing and isinstance(ws_step, dict) and ws_step.get("success"):
            ws_data = ws_step.get("data")
            if isinstance(ws_data, dict) and ws_data:
                observation.workspace_listing = dict(ws_data)
        record.observation = observation
        return observation

    async def _finalize_with_verification(self, record: OperatorTaskRecord) -> OperatorTaskRecord:
        """Executes independent verification checks before marking task COMPLETED."""
        record.state = OperatorTaskState.VERIFYING
        self._emit_live_progress(record, 'VERIFY', 'Deterministic verification & grounded response synthesis...')
        await self.journal.save(record)

        checks_run: List[str] = ["observation_integrity_check"]
        evidence_list: List[str] = []

        observation = self._backfill_observation_from_steps(record)
        git_ok = bool(observation.git_status)
        workspace_entries = (
            observation.workspace_listing.get("entries")
            if isinstance(observation.workspace_listing, dict)
            else None
        )
        workspace_ok = bool(
            observation.workspace_listing
            and (workspace_entries is None or isinstance(workspace_entries, list))
        )
        # A captured workspace listing is observation evidence on par with a
        # git snapshot for read-only diagnostic missions; a task with neither
        # (and no successful step backfill) still fails verification below.
        obs_ok = git_ok or workspace_ok
        if git_ok:
            branch = observation.git_status.get("branch", "unknown")
            commit = observation.git_status.get("head_commit", "unknown")
            evidence_list.append(f"Git snapshot verified: {branch}@{commit}")
        if workspace_ok:
            entry_count = len(workspace_entries) if isinstance(workspace_entries, list) else 0
            evidence_list.append(f"Workspace listing verified: {entry_count} entries")

        if record.boost_report is not None:
            checks_run.append("boost_deep_report_integrity_check")
            evidence_list.append(
                f"Operator Boost 27B verified ({record.boost_report.boost_run_id}, "
                f"confidence={record.boost_report.confidence_estimate:.2f})"
            )

        steps_ok = True
        if record.step_execution_output:
            for t_name, out in record.step_execution_output.items():
                checks_run.append(f"tool_result_check:{t_name}")
                if not out.get("success"):
                    steps_ok = False
                elif out.get("evidence"):
                    evidence_list.append(str(out["evidence"]))

        verified = obs_ok and steps_ok
        record.verification = VerificationReport(
            verified=verified,
            checks_run=checks_run,
            evidence=evidence_list,
            summary=(
                "Independent verification passed with live runtime evidence."
                if verified
                else "Verification failed due to missing observation or failed diagnostic step."
            ),
        )

        if verified:
            record.state = OperatorTaskState.COMPLETED
            sections: List[str] = []
            plan_summary = (record.validated_plan.summary if record.validated_plan else "").strip()
            if plan_summary:
                sections.append(plan_summary)

            inst_lower = (record.instruction or "").lower()
            executed_tools = set((record.step_execution_output or {}).keys())
            wants_git = "git_status_inspect" in executed_tools or any(
                k in inst_lower for k in ("git", "گیت", "برنچ", "کامیت", "مخزن", "تغییرات", "status")
            )
            wants_files = "workspace_list_files" in executed_tools or any(
                k in inst_lower for k in ("فایل", "پوشه", "لیست", "دایرکتوری", "ساختار", "file", "folder", "dir", "list", "ls")
            )

            if wants_git and record.observation and record.observation.git_status:
                gs = record.observation.git_status
                status_lines = gs.get("status_lines") or []
                changed_preview = "\n".join(f"  {line}" for line in status_lines[:20]) if status_lines else "  (working tree clean)"
                sections.append(
                    f"Git repository status:\n"
                    f"- Active branch: {gs.get('branch', 'unknown')} @ {gs.get('head_commit', 'unknown')}\n"
                    f"- Working-tree changes ({len(status_lines)}):\n{changed_preview}"
                )

            # Render explicit workspace listing only when requested or explicitly executed
            ws_step = (record.step_execution_output or {}).get("workspace_list_files")
            ws_data = (ws_step.get("data") if isinstance(ws_step, dict) else None) or (
                record.observation.workspace_listing if (wants_files and record.observation) else None
            )
            if isinstance(ws_data, dict) and isinstance(ws_data.get("entries"), list):
                sub_label = ws_data.get("subpath") or "."
                formatted_entries = []
                for ent in ws_data["entries"][:50]:
                    icon = "📁" if ent.get("type") == "dir" else "📄"
                    size_txt = f" ({ent['size_bytes']} B)" if ent.get("size_bytes") is not None else ""
                    formatted_entries.append(f"  {icon} {ent.get('name')}{size_txt}")
                entries_block = "\n".join(formatted_entries) if formatted_entries else "  (empty directory)"
                sections.append(f"Files and directories ({sub_label}):\n{entries_block}")

            # Render outputs of any executed diagnostic or sandbox file tools
            if record.step_execution_output:
                for tool_name, out in record.step_execution_output.items():
                    if tool_name == "workspace_list_files":
                        continue
                    data_obj = out.get("data") if isinstance(out, dict) else None
                    if isinstance(data_obj, dict):
                        if "content" in data_obj:
                            snippet = str(data_obj["content"])[:3500]
                            sections.append(f"File contents ({data_obj.get('file_path', tool_name)}):\n```\n{snippet}\n```")
                        elif "unified_diff" in data_obj:
                            sections.append(f"Change preview ({data_obj.get('file_path', tool_name)}):\n```diff\n{data_obj['unified_diff']}\n```")
                        elif "matches" in data_obj and isinstance(data_obj["matches"], list):
                            q_str = data_obj.get("query", "")
                            art_title = str(data_obj.get("article_title") or "").strip()
                            art_excerpt = str(data_obj.get("article_excerpt") or "").strip()
                            if art_excerpt:
                                header_lbl = f"Offline document content ({art_title or q_str}):"
                                sections.append(f"{header_lbl}\n```\n{art_excerpt}\n```")
                            m_lines = [
                                f"  • [{m.get('archive', 'zim')}] {m.get('title', '')}"
                                for m in data_obj["matches"][:8]
                            ]
                            m_block = "\n".join(m_lines) if m_lines else "  (no matching items)"
                            sections.append(f"Related articles in the offline Kiwix library ({q_str}):\n{m_block}")
                        elif "stdout" in data_obj:
                            sections.append(f"Output of {tool_name}:\n```\n{str(data_obj['stdout'])[:2500]}\n```")

            if record.boost_report is not None:
                sections.append(f"Operator Boost (27B) Analysis: {record.boost_report.analysis_summary}")

            # Grounded retrieval excerpts stay in structured `record.understanding`
            # metadata (surfaced by the UI sources pill & Inspector) instead of
            # polluting the main user-facing / TTS-spoken answer text.
            sections.append(f"Verification: {record.verification.summary}")
            # English-native: final_response is emitted exactly as assembled
            # above (no Persian post-processing/rewrite layer).
            record.final_response = "\n\n".join(sections).strip()
        else:
            record.state = OperatorTaskState.FAILED
            record.error_message = record.verification.summary

        await self.journal.save(record)
        return record
