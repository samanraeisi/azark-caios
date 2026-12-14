"""
Hermes Orchestrator for AZARK OS (Phase 1 Canonical Path + Phase 2 Agent Control Plane).
Coordinates task plans through Planner-Critic, manages RAHC routing,
orchestrates multi-agent parent/child workflows with capability selection,
task-scoped tool grants, bounded retries, deadlines, checkpoints, restart recovery,
and evidence aggregation.
"""

from __future__ import annotations

import asyncio
import logging
import os
from collections import OrderedDict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional
from uuid import UUID, uuid4

from core.agents.base import BaseAgent
from core.agents.runtime_contract import (
    AgentExecutionMode,
    AgentResult,
    AgentRuntimeProtocol,
    AgentTask,
)
from core.agents.schemas import AgentOutput, TaskContext
from core.llm import rahc_schemas
from core.llm.translation_normalizer import normalize_instruction_to_english
from core.planner.critic import HeuristicCritic
from core.planner.engine import PlannerCriticEngine
from core.planner.policy_bridge import PlannerPolicyBridge
from core.planner.schemas import PlanVersion
from nexus.domain.events import AzarkEvent
from nexus.domain.tasks import (
    TERMINAL_WORKFLOW_TASK_STATES,
    Task,
    TaskState,
    Workflow,
    WorkflowState,
)

logger = logging.getLogger("AZARK.Nexus.Hermes")

_REPO_ROOT = Path(__file__).resolve().parents[5]
_EVENT_FIELDS = getattr(AzarkEvent, "model_fields", None) or getattr(AzarkEvent, "__dataclass_fields__", {})
_EVENT_HAS_SOURCE = "source" in _EVENT_FIELDS
_EVENT_HAS_TRACE_ID = "trace_id" in _EVENT_FIELDS
_MAX_CACHED_WORKFLOWS = 500
_MAX_IDEMPOTENCY_ENTRIES = 1000


class HermesOrchestrator:
    """Primary Agent Control Plane for AZARK OS."""

    def __init__(
        self,
        engine: Optional[PlannerCriticEngine] = None,
        bridge: Optional[PlannerPolicyBridge] = None,
        critic: Optional[HeuristicCritic] = None,
        agent_registry: Optional[Any] = None,
        execution_engine: Optional[Any] = None,
        model_router: Optional[Any] = None,
        runtime_adapter: Optional[AgentRuntimeProtocol] = None,
        event_bus: Optional[Any] = None,
        permission_bridge: Optional[Any] = None,
        **kwargs: Any,
    ):
        self.engine = engine or PlannerCriticEngine(max_revisions=3, auto_repair=True)
        self.bridge = bridge or PlannerPolicyBridge()
        self.critic = critic or HeuristicCritic()
        self.agent_registry = agent_registry
        self.execution_engine = execution_engine
        self.model_router = model_router
        self.runtime_adapter = runtime_adapter
        self.event_bus = event_bus
        self.permission_bridge = permission_bridge or getattr(runtime_adapter, "permission_bridge", None)
        self.extra_kwargs = kwargs

        # Phase 2 control plane state (bounded caches to prevent unbounded RAM growth)
        self._workflows: "OrderedDict[UUID, Workflow]" = OrderedDict()
        self._cancelled_workflows: set[UUID] = set()
        self._idempotency_results: "OrderedDict[str, Dict[str, Any]]" = OrderedDict()

    def _store_workflow(self, workflow: Workflow) -> None:
        self._workflows[workflow.id] = workflow
        self._workflows.move_to_end(workflow.id)
        while len(self._workflows) > _MAX_CACHED_WORKFLOWS:
            evicted_id, _ = self._workflows.popitem(last=False)
            self._cancelled_workflows.discard(evicted_id)

    def _store_idempotency_result(self, key: str, data: Dict[str, Any]) -> None:
        self._idempotency_results[key] = dict(data)
        self._idempotency_results.move_to_end(key)
        while len(self._idempotency_results) > _MAX_IDEMPOTENCY_ENTRIES:
            self._idempotency_results.popitem(last=False)

    @staticmethod
    def _resolve_trace_id(context: Optional[Any]) -> Any:
        if context is None:
            return uuid4()
        if isinstance(context, dict):
            return context.get("trace_id") or context.get("user_id") or uuid4()
        user_id = getattr(context, "user_id", None)
        if user_id is not None:
            return user_id
        trace_id = getattr(context, "trace_id", None)
        return trace_id if trace_id is not None else uuid4()

    @staticmethod
    def _build_event(event_type: str, trace_id: Any, data: Dict[str, Any]) -> AzarkEvent:
        kwargs: Dict[str, Any] = {"type": event_type, "data": data}
        if _EVENT_HAS_SOURCE:
            kwargs["source"] = "hermes_core"
        if _EVENT_HAS_TRACE_ID:
            kwargs["trace_id"] = trace_id
        return AzarkEvent(**kwargs)

    async def _publish_event(self, event_type: str, trace_id: Any, data: Dict[str, Any]) -> None:
        if not self.event_bus or not hasattr(self.event_bus, "publish"):
            return
        try:
            event = self._build_event(event_type=event_type, trace_id=trace_id, data=data)
            await self.event_bus.publish(event)
        except Exception as exc:
            logger.warning("EventBus publish failed for '%s' (non-fatal): %s", event_type, exc)

    def orchestrate_plan(self, plan: PlanVersion, user_id: str = "azark_system") -> Dict[str, Any]:
        report = self.engine.evaluate_plan(plan=plan, critic_fn=self.critic.critique)
        return self.bridge.process_report(report=report, plan=plan, user_id=user_id)

    # ------------------------------------------------------------------
    # Phase 2: Multi-Agent Control Plane
    # ------------------------------------------------------------------

    def select_agent_for_task(self, task: Task) -> BaseAgent:
        """Selects a healthy capable agent and computes its non-escalating tool scope."""
        if not self.agent_registry:
            raise RuntimeError("AgentRegistry is not wired to HermesOrchestrator.")

        agent: Optional[BaseAgent] = None
        if task.assigned_agent:
            candidate = self.agent_registry.get_agent(task.assigned_agent)
            if candidate and candidate.config.health == "HEALTHY":
                agent = candidate

        if agent is None:
            caps = list(task.required_capabilities or task.input_data.get("required_capabilities", []))
            agent = self.agent_registry.find_best_agent(
                domain=task.domain or "general",
                required_capabilities=caps,
            )

        if agent is None:
            raise LookupError(
                f"No healthy agent found for task '{task.id}' "
                f"(domain={task.domain}, capabilities={task.required_capabilities})."
            )

        agent_tools = set(agent.config.tools or [])
        if task.allowed_tools:
            unauthorized = set(task.allowed_tools) - agent_tools
            if unauthorized:
                raise PermissionError(
                    f"Privilege escalation blocked: Agent '{agent.config.agent_id}' is not authorized "
                    f"for requested tools {sorted(unauthorized)}."
                )
            scoped_tools = sorted(set(task.allowed_tools) & agent_tools)
        else:
            scoped_tools = sorted(agent_tools)

        task.assigned_agent = agent.config.agent_id
        task.allowed_tools = scoped_tools
        return agent

    @staticmethod
    def _record_checkpoint(task: Task, stage: str, detail: Dict[str, Any]) -> None:
        now_dt = datetime.now(timezone.utc)
        now_iso = now_dt.isoformat()
        history = list(task.checkpoint.get("history", []))
        history.append({"stage": stage, "at": now_iso, **detail})
        task.checkpoint = {
            "last_stage": stage,
            "updated_at": now_iso,
            "retry_count": task.retry_count,
            "assigned_agent": task.assigned_agent,
            "history": history[-20:],
        }
        task.updated_at = now_dt

    async def cancel_workflow(self, workflow_id: UUID, reason: str = "Cancelled by operator") -> Optional[Workflow]:
        self._cancelled_workflows.add(workflow_id)
        wf = self._workflows.get(workflow_id)
        if wf is None:
            return None

        wf.state = WorkflowState.CANCELLED
        for task in wf.tasks:
            if task.state not in TERMINAL_WORKFLOW_TASK_STATES:
                task.state = TaskState.CANCELLED
                task.status = TaskState.CANCELLED.value
                task.error_message = reason
                self._record_checkpoint(task, "CANCELLED", {"reason": reason})
                await self._publish_event(
                    "agent.task.cancelled",
                    wf.id,
                    {
                        "workflow_id": str(wf.id),
                        "task_id": str(task.id),
                        "agent_id": task.assigned_agent,
                        "reason": reason,
                    },
                )
        return wf

    async def recover_interrupted_workflows(self, auto_resume: bool = True) -> List[Dict[str, Any]]:
        """Resumes eligible interrupted tasks or terminates ineligible ones cleanly."""
        summaries: List[Dict[str, Any]] = []
        inflight_states = {
            TaskState.ASSIGNED,
            TaskState.RUNNING,
            TaskState.OBSERVING,
            TaskState.EVALUATING,
            TaskState.RETRYING,
            TaskState.INTERRUPTED,
        }

        for wf in list(self._workflows.values()):
            if wf.id in self._cancelled_workflows:
                continue
            had_interrupted = False
            for task in wf.tasks:
                if task.state in inflight_states:
                    had_interrupted = True
                    resumable = bool(task.input_data.get("resumable", True))
                    if auto_resume and resumable and task.retry_count < task.max_retries:
                        task.retry_count += 1
                        task.state = TaskState.PENDING
                        task.status = TaskState.PENDING.value
                        self._record_checkpoint(task, "RECOVERED_FOR_RESUME", {"retry_count": task.retry_count})
                    else:
                        task.state = TaskState.FAILED
                        task.status = TaskState.FAILED.value
                        task.error_message = "Interrupted across restart and ineligible for automatic resume."
                        self._record_checkpoint(task, "INTERRUPTED_TERMINATED", {"reason": task.error_message})

            if had_interrupted:
                summaries.append(await self.orchestrate_multi_agent_workflow(wf))

        return summaries

    async def _execute_single_workflow_task(
        self,
        workflow: Workflow,
        task: Task,
        dependency_outputs: Dict[UUID, Dict[str, Any]],
    ) -> None:
        if workflow.id in self._cancelled_workflows or task.state == TaskState.CANCELLED:
            task.state = TaskState.CANCELLED
            task.status = TaskState.CANCELLED.value
            return

        if task.idempotency_key and task.idempotency_key in self._idempotency_results:
            task.output_data = dict(self._idempotency_results[task.idempotency_key])
            task.state = TaskState.COMPLETED
            task.status = TaskState.COMPLETED.value
            self._record_checkpoint(task, "IDEMPOTENT_REPLAY", {"idempotency_key": task.idempotency_key})
            return

        if task.deadline_at and datetime.now(timezone.utc) > task.deadline_at:
            task.state = TaskState.FAILED
            task.status = TaskState.FAILED.value
            task.error_message = f"Task '{task.id}' missed deadline ({task.deadline_at.isoformat()})."
            self._record_checkpoint(task, "DEADLINE_EXCEEDED", {"error": task.error_message})
            return

        try:
            agent = self.select_agent_for_task(task)
        except Exception as exc:
            task.state = TaskState.FAILED
            task.status = TaskState.FAILED.value
            task.error_message = str(exc)
            self._record_checkpoint(task, "SELECTION_FAILED", {"error": str(exc)})
            await self._publish_event(
                "agent.task.failed",
                workflow.id,
                {"workflow_id": str(workflow.id), "task_id": str(task.id), "error": str(exc)},
            )
            return

        task.state = TaskState.ASSIGNED
        task.status = TaskState.ASSIGNED.value
        self._record_checkpoint(
            task,
            "ASSIGNED",
            {"agent_id": agent.config.agent_id, "allowed_tools": task.allowed_tools},
        )
        await self._publish_event(
            "agent.task.assigned",
            workflow.id,
            {
                "workflow_id": str(workflow.id),
                "task_id": str(task.id),
                "parent_task_id": str(task.parent_task_id) if task.parent_task_id else None,
                "agent_id": agent.config.agent_id,
                "allowed_tools": list(task.allowed_tools),
            },
        )

        attempts_allowed = max(0, int(task.max_retries)) + 1
        last_error: Optional[str] = None

        for attempt in range(attempts_allowed):
            if workflow.id in self._cancelled_workflows:
                task.state = TaskState.CANCELLED
                task.status = TaskState.CANCELLED.value
                return

            if attempt > 0:
                task.retry_count = attempt
                task.state = TaskState.RETRYING
                task.status = TaskState.RETRYING.value
                self._record_checkpoint(task, "RETRYING", {"attempt": attempt + 1})

            task.state = TaskState.RUNNING
            task.status = TaskState.RUNNING.value

            upstream_context = {
                str(dep_id): dependency_outputs.get(dep_id, {})
                for dep_id in task.dependencies
            }
            ctx = TaskContext(
                task_id=task.id,
                trace_id=workflow.id,
                agent_id=agent.config.agent_id,
                allowed_tools=list(task.allowed_tools),
                prompt=task.description or task.title,
                world_state={
                    "input_data": dict(task.input_data),
                    "upstream_outputs": upstream_context,
                    "checkpoint": dict(task.checkpoint),
                },
            )

            try:
                # Invoke canonical BaseAgent.execute(ctx)
                coro = agent.execute(ctx)
                if task.deadline_seconds and task.deadline_seconds > 0:
                    output: AgentOutput = await asyncio.wait_for(coro, timeout=task.deadline_seconds)
                else:
                    output = await coro

                if output.success:
                    task.output_data = dict(output.result_data or {})
                    task.state = TaskState.COMPLETED
                    task.status = TaskState.COMPLETED.value
                    task.error_message = None
                    if task.idempotency_key:
                        self._store_idempotency_result(task.idempotency_key, task.output_data)
                    self._record_checkpoint(
                        task,
                        "COMPLETED",
                        {"agent_id": agent.config.agent_id, "attempt": attempt + 1},
                    )
                    await self._publish_event(
                        "agent.task.completed",
                        workflow.id,
                        {
                            "workflow_id": str(workflow.id),
                            "task_id": str(task.id),
                            "agent_id": agent.config.agent_id,
                            "attempt": attempt + 1,
                        },
                    )
                    return

                last_error = output.error_message or "Agent reported unsuccessful execution."
            except asyncio.TimeoutError:
                last_error = f"Task '{task.id}' timed out after {task.deadline_seconds}s."
                self._record_checkpoint(task, "TIMEOUT", {"attempt": attempt + 1, "error": last_error})
            except Exception as exc:
                last_error = str(exc)
                self._record_checkpoint(task, "ATTEMPT_ERROR", {"attempt": attempt + 1, "error": last_error})

        task.state = TaskState.FAILED
        task.status = TaskState.FAILED.value
        task.error_message = last_error or "Task failed after exhausting bounded retries."
        self._record_checkpoint(task, "FAILED", {"error": task.error_message, "retries": task.retry_count})
        await self._publish_event(
            "agent.task.failed",
            workflow.id,
            {
                "workflow_id": str(workflow.id),
                "task_id": str(task.id),
                "agent_id": task.assigned_agent,
                "error": task.error_message,
            },
        )

    async def orchestrate_multi_agent_workflow(
        self,
        workflow: Workflow,
        context: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        """Executes a parent/child multi-agent workflow with evidence aggregation."""
        self._store_workflow(workflow)
        if workflow.id in self._cancelled_workflows:
            workflow.state = WorkflowState.CANCELLED
            return {
                "workflow_id": str(workflow.id),
                "status": workflow.state.value,
                "tasks": [t.model_dump(mode="json") for t in workflow.tasks],
                "aggregated_evidence": [],
                "completion_verified": False,
            }

        workflow.state = WorkflowState.RUNNING
        task_map: Dict[UUID, Task] = {t.id: t for t in workflow.tasks}
        dependency_outputs: Dict[UUID, Dict[str, Any]] = {
            t.id: dict(t.output_data)
            for t in workflow.tasks
            if t.state == TaskState.COMPLETED
        }

        while True:
            if workflow.id in self._cancelled_workflows:
                workflow.state = WorkflowState.CANCELLED
                break

            remaining = [t for t in workflow.tasks if t.state not in TERMINAL_WORKFLOW_TASK_STATES]
            if not remaining:
                break

            progressed = False
            ready_tasks: List[Task] = []
            for task in remaining:
                dep_ids = list(task.dependencies)
                if task.parent_task_id and task.parent_task_id in task_map and task.parent_task_id not in dep_ids:
                    dep_ids.append(task.parent_task_id)

                failed_deps = [
                    d
                    for d in dep_ids
                    if d in task_map
                    and task_map[d].state in (TaskState.FAILED, TaskState.CANCELLED, TaskState.BLOCKED)
                ]
                if failed_deps:
                    task.state = TaskState.BLOCKED
                    task.status = TaskState.BLOCKED.value
                    task.error_message = f"Blocked by failed/cancelled upstream dependency: {failed_deps[0]}"
                    self._record_checkpoint(task, "BLOCKED", {"blocked_by": str(failed_deps[0])})
                    progressed = True
                    continue

                ready = all(
                    d not in task_map or task_map[d].state == TaskState.COMPLETED
                    for d in dep_ids
                )
                if ready:
                    ready_tasks.append(task)

            if ready_tasks:
                if len(ready_tasks) == 1:
                    await self._execute_single_workflow_task(workflow, ready_tasks[0], dependency_outputs)
                else:
                    await asyncio.gather(
                        *(
                            self._execute_single_workflow_task(workflow, t, dependency_outputs)
                            for t in ready_tasks
                        )
                    )
                for t in ready_tasks:
                    if t.state == TaskState.COMPLETED:
                        dependency_outputs[t.id] = dict(t.output_data)
                progressed = True

            if not progressed:
                for task in remaining:
                    task.state = TaskState.BLOCKED
                    task.status = TaskState.BLOCKED.value
                    task.error_message = "Unresolvable or cyclic task dependency detected."
                    self._record_checkpoint(task, "BLOCKED_CYCLE", {"error": task.error_message})
                break

        evidence_bundle: List[Dict[str, Any]] = []
        all_completed = True
        criteria_ok = True

        for task in workflow.tasks:
            if task.state != TaskState.COMPLETED:
                all_completed = False
            else:
                for req_key in task.completion_criteria:
                    if req_key not in task.output_data:
                        criteria_ok = False
                        task.state = TaskState.FAILED
                        task.status = TaskState.FAILED.value
                        task.error_message = f"Completion criterion '{req_key}' missing from task output."
                        all_completed = False
                        break

            evidence_bundle.append(
                {
                    "task_id": str(task.id),
                    "parent_task_id": str(task.parent_task_id) if task.parent_task_id else None,
                    "agent_id": task.assigned_agent,
                    "state": task.state.value,
                    "output_data": dict(task.output_data),
                    "checkpoint": dict(task.checkpoint),
                    "error_message": task.error_message,
                }
            )

        workflow.aggregated_evidence = evidence_bundle
        workflow.completion_verified = bool(all_completed and criteria_ok and len(workflow.tasks) > 0)

        if workflow.id in self._cancelled_workflows:
            workflow.state = WorkflowState.CANCELLED
        elif workflow.completion_verified:
            workflow.state = WorkflowState.COMPLETED
        else:
            workflow.state = WorkflowState.FAILED

        workflow.checkpoint = {
            "state": workflow.state.value,
            "completion_verified": workflow.completion_verified,
            "completed_tasks": sum(1 for t in workflow.tasks if t.state == TaskState.COMPLETED),
            "total_tasks": len(workflow.tasks),
            "updated_at": datetime.now(timezone.utc).isoformat(),
        }

        await self._publish_event(
            "workflow.completed",
            workflow.id,
            {
                "workflow_id": str(workflow.id),
                "status": workflow.state.value,
                "completion_verified": workflow.completion_verified,
                "total_tasks": len(workflow.tasks),
            },
        )

        return {
            "workflow_id": str(workflow.id),
            "status": workflow.state.value,
            "completion_verified": workflow.completion_verified,
            "checkpoint": dict(workflow.checkpoint),
            "aggregated_evidence": evidence_bundle,
            "tasks": [t.model_dump(mode="json") for t in workflow.tasks],
        }

    # ------------------------------------------------------------------
    # Phase 1 Canonical Single-Request Pipeline
    # ------------------------------------------------------------------

    async def process_request(self, prompt: str, context: Optional[Any] = None) -> Dict[str, Any]:
        workflow_id = str(uuid4())
        trace_id = self._resolve_trace_id(context)

        await self._publish_event(
            "request.received",
            trace_id,
            {"workflow_id": workflow_id, "prompt_length": len(prompt or "")},
        )
        await self._publish_event("task.started", trace_id, {"workflow_id": workflow_id})

        tx_norm = normalize_instruction_to_english(prompt)
        normalized_prompt = tx_norm.english_text

        await self._publish_event("routing.started", trace_id, {"workflow_id": workflow_id})

        route_result = None
        routing_exception: Optional[str] = None
        if self.model_router and hasattr(self.model_router, "route_and_generate"):
            try:
                route_result = await self.model_router.route_and_generate(
                    prompt=normalized_prompt,
                    context=context,
                )
            except Exception as exc:
                routing_exception = str(exc)

        selected_route = getattr(route_result, "selected_route", getattr(route_result, "route", None))
        route_label = (
            selected_route.value
            if hasattr(selected_route, "value")
            else str(selected_route or "UNKNOWN")
        )
        provider_used = getattr(route_result, "provider_used", None) or "unknown_provider"

        await self._publish_event(
            "routing.completed",
            trace_id,
            {"workflow_id": workflow_id, "route": route_label, "provider": provider_used},
        )
        await self._publish_event(
            "inference.started",
            trace_id,
            {"workflow_id": workflow_id, "route": route_label, "provider": provider_used},
        )

        route_error = routing_exception or getattr(route_result, "error", None)
        if route_error:
            await self._publish_event(
                "inference.completed",
                trace_id,
                {"workflow_id": workflow_id, "route": route_label, "provider": provider_used, "status": "FAILED"},
            )
            await self._publish_event(
                "task.completed",
                trace_id,
                {"workflow_id": workflow_id, "status": WorkflowState.FAILED.value},
            )
            await self._publish_event(
                "request.completed",
                trace_id,
                {"workflow_id": workflow_id, "status": WorkflowState.FAILED.value},
            )
            return {
                "workflow_id": workflow_id,
                "status": WorkflowState.FAILED.value,
                "route": route_label,
                "provider": provider_used,
                "results": [
                    {
                        "success": False,
                        "output": {
                            "error": str(route_error),
                            "route": route_label,
                            "provider": provider_used,
                        },
                    }
                ],
            }

        is_d0 = selected_route in (rahc_schemas.OperationalPath.D0_DETERMINISTIC, "D0")
        is_agentic = (
            selected_route
            in (
                rahc_schemas.OperationalPath.D2_FAST_MULTI,
                rahc_schemas.OperationalPath.D3_DEEP_WORKER,
                "D2",
                "D3",
            )
            or "[ROUTE:D2]" in normalized_prompt
            or "[ROUTE:D3]" in normalized_prompt
        )

        if is_agentic and self.runtime_adapter:
            agent_result = await self._execute_via_agent_runtime(normalized_prompt, context)
            agent_ok = bool(getattr(agent_result, "success", True))
            final_status = WorkflowState.COMPLETED.value if agent_ok else WorkflowState.FAILED.value
            await self._publish_event(
                "inference.completed",
                trace_id,
                {"workflow_id": workflow_id, "route": route_label, "provider": provider_used, "status": final_status},
            )
            await self._publish_event(
                "task.completed",
                trace_id,
                {"workflow_id": workflow_id, "status": final_status},
            )
            await self._publish_event(
                "request.completed",
                trace_id,
                {"workflow_id": workflow_id, "status": final_status},
            )
            return {
                "workflow_id": workflow_id,
                "status": final_status,
                "route": route_label,
                "provider": provider_used,
                "results": [
                    {
                        "success": agent_ok,
                        "output": {
                            "summary": getattr(agent_result, "summary", ""),
                            "modified_files": getattr(agent_result, "modified_files", []),
                            "route": route_label,
                            "provider": provider_used,
                        },
                    }
                ],
            }

        response_text = getattr(route_result, "response", None)
        output_payload: Dict[str, Any] = {
            "response": response_text if response_text is not None else "",
            "route": route_label,
            "provider": provider_used,
        }
        if is_d0:
            output_payload["message"] = f"D0 deterministic path completed via {provider_used}."

        await self._publish_event(
            "inference.completed",
            trace_id,
            {"workflow_id": workflow_id, "route": route_label, "provider": provider_used, "status": WorkflowState.COMPLETED.value},
        )
        await self._publish_event(
            "task.completed",
            trace_id,
            {"workflow_id": workflow_id, "status": WorkflowState.COMPLETED.value},
        )
        await self._publish_event(
            "request.completed",
            trace_id,
            {"workflow_id": workflow_id, "status": WorkflowState.COMPLETED.value},
        )

        return {
            "workflow_id": workflow_id,
            "status": WorkflowState.COMPLETED.value,
            "route": route_label,
            "provider": provider_used,
            "results": [{"success": True, "output": output_payload}],
        }

    def _format_shell_history_for_runtime(self, workspace_abs: str, context: Optional[Any] = None) -> str:
        """Builds a compact shell history snippet from persisted opencode.db when available."""
        if isinstance(context, dict) and context.get("include_shell_history") is False:
            return ""
        try:
            hist = self.get_shell_history_context(
                project_dir=workspace_abs,
                limit_sessions=2,
                limit_messages=4,
            )
        except Exception as exc:
            logger.debug("Shell history context lookup skipped: %s", exc)
            return ""

        sessions = hist.get("sessions") or []
        messages = hist.get("messages") or []
        if not sessions and not messages:
            return ""

        lines: list[str] = ["[Recent Shell Terminal Context]"]
        for s in sessions[:2]:
            title = s.get("title") or s.get("slug") or s.get("id")
            lines.append(f"- Session {s.get('id')}: {title} (dir={s.get('directory')})")
        for m in messages[:4]:
            preview = str(m.get("preview") or "").replace("\n", " ")[:180]
            lines.append(f"  * [{m.get('type')}] {preview}")
        return "\n".join(lines)[:900]

    async def _execute_via_agent_runtime(self, prompt: str, context: Optional[Any] = None) -> AgentResult:
        default_ws = os.getenv("AZARK_WORKSPACE_ROOT") or str(_REPO_ROOT)
        workspace_abs = str(getattr(self.runtime_adapter, "workspace_root", None) or default_ws)
        exec_mode = AgentExecutionMode.READ_ONLY_PLAN
        if isinstance(context, dict) and context.get("execution_mode"):
            exec_mode = AgentExecutionMode(context["execution_mode"])
        elif hasattr(context, "execution_mode") and getattr(context, "execution_mode") is not None:
            exec_mode = AgentExecutionMode(getattr(context, "execution_mode"))

        shell_block = self._format_shell_history_for_runtime(workspace_abs, context)
        runtime_instruction = f"{prompt}\n\n{shell_block}" if shell_block else prompt

        task = AgentTask(
            task_id=uuid4(),
            trace_id=str(uuid4()),
            instruction=runtime_instruction,
            execution_mode=exec_mode,
            workspace_dir=workspace_abs,
        )
        session = await self.runtime_adapter.start_session(task)

        if hasattr(self.runtime_adapter, "send_message"):
            await self.runtime_adapter.send_message(session.session_id, runtime_instruction)
        elif hasattr(self.runtime_adapter, "send_prompt"):
            await self.runtime_adapter.send_prompt(session.session_id, runtime_instruction)

        if hasattr(self.runtime_adapter, "stream_events"):
            async for event in self.runtime_adapter.stream_events(session.session_id):
                if self.event_bus and hasattr(self.event_bus, "publish"):
                    try:
                        await self.event_bus.publish(event)
                    except Exception as exc:
                        logger.warning("Runtime adapter event publish failed: %s", exc)

        return await self.runtime_adapter.inspect_result(session.session_id)

    def get_shell_history_context(
        self,
        project_dir: Optional[str] = None,
        limit_sessions: int = 2,
        limit_messages: int = 6,
    ) -> Dict[str, Any]:
        """Reads persisted OpenCode shell history (opencode.db) + memory records for engineering loops."""
        import hashlib
        import sqlite3

        base_root = Path(
            os.getenv(
                "AZARK_SHELL_PERSIST_ROOT",
                str(Path(__file__).resolve().parents[3] / "azark_data" / "shell_home"),
            )
        )
        candidate_dbs: list[Path] = []
        if project_dir:
            abs_p = str(Path(project_dir).resolve())
            p_hash = hashlib.sha256(abs_p.encode("utf-8")).hexdigest()[:12]
            candidate_dbs.append(base_root / p_hash / "home" / ".local" / "share" / "opencode" / "opencode.db")
        if base_root.exists():
            candidate_dbs.extend(sorted(base_root.glob("*/home/.local/share/opencode/opencode.db")))

        sessions_out: list[Dict[str, Any]] = []
        messages_out: list[Dict[str, Any]] = []
        seen_dbs: set[Path] = set()

        for db_path in candidate_dbs:
            if db_path in seen_dbs or not db_path.exists():
                continue
            seen_dbs.add(db_path)
            try:
                con = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
                cur = con.cursor()
                for row in cur.execute(
                    "SELECT id, slug, directory, title, time_updated FROM session_v2 ORDER BY rowid DESC LIMIT ?",
                    (limit_sessions,),
                ).fetchall():
                    sessions_out.append(
                        {
                            "id": row[0],
                            "slug": row[1],
                            "directory": row[2],
                            "title": row[3],
                            "time_updated": row[4],
                        }
                    )
                for mrow in cur.execute(
                    "SELECT id, session_id, type, substr(data, 1, 320) FROM session_message ORDER BY rowid DESC LIMIT ?",
                    (limit_messages,),
                ).fetchall():
                    messages_out.append(
                        {
                            "id": mrow[0],
                            "session_id": mrow[1],
                            "type": mrow[2],
                            "preview": mrow[3],
                        }
                    )
                con.close()
            except Exception as exc:
                logger.debug("Shell DB read skipped (%s): %s", db_path, exc)

        return {
            "sessions": sessions_out[:limit_sessions],
            "messages": messages_out[:limit_messages],
        }

    async def execute_authorized_action(
        self,
        task: AgentTask,
        session_id: str,
        action_id: str,
        tool_name: str,
        raw_arguments: Dict[str, Any],
        agent_id: Optional[str] = None,
        allowed_tools: Optional[List[str]] = None,
    ) -> Any:
        if self.execution_engine is None:
            raise RuntimeError("SECURITY POLICY GATE: AsyncExecutionEngine is not wired to HermesOrchestrator.")

        sanitized_args, injection_detected = self.execution_engine.sanitize_arguments(raw_arguments)
        if injection_detected:
            return await self.execution_engine.execute_action(
                task_id=str(task.task_id),
                action_id=str(action_id),
                tool_name=tool_name,
                raw_arguments=raw_arguments,
                approval_grant_id=None,
                agent_id=agent_id,
                allowed_tools=allowed_tools,
            )

        grant_id = None
        if self.permission_bridge is not None:
            from core.agents.runtime_contract import AgentPermissionRequest

            _, fp = self.permission_bridge.normalize_and_fingerprint(
                task,
                action_id,
                tool_name,
                sanitized_args,
            )
            perm_req = AgentPermissionRequest(
                session_id=session_id,
                transport_request_id=action_id,
                tool_name=tool_name,
                tool_arguments=sanitized_args,
                action_fingerprint=fp,
                metadata={"task_id": str(task.task_id), "agent_id": agent_id},
            )
            approved, evaluated_grant_id, _ = await self.permission_bridge.evaluate_request(
                task,
                session_id,
                perm_req,
            )
            if not approved:
                from core.tools.schemas import ToolResult

                return ToolResult(
                    success=False,
                    data=None,
                    evidence="POLICY_GATE_BLOCKED",
                    error_message=f"SECURITY POLICY GATE: Action '{tool_name}' denied by AgentPermissionBridge.",
                )
            grant_id = evaluated_grant_id

        return await self.execution_engine.execute_action(
            task_id=str(task.task_id),
            action_id=str(action_id),
            tool_name=tool_name,
            raw_arguments=sanitized_args,
            approval_grant_id=grant_id,
            agent_id=agent_id,
            allowed_tools=allowed_tools,
        )


HermesCore = HermesOrchestrator
