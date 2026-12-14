"""
Phase 2 Agent Control Plane Hardening Regression Suite:
Verifies all 4 acceptance criteria from Section 8 (Phase 2) of the Roadmap:
1. At least two specialized agents selected by capability and run through HermesOrchestrator
   with parent/child subtask dependencies and evidence aggregation.
2. Agents cannot escalate tool permissions beyond their allowlist (both in BaseAgent and
   AsyncExecutionEngine) or bypass PolicyGate.
3. Failed/interrupted tasks retry within bounded retry budgets or terminate/resume according
   to documented state rules (deadlines, cancellation, restart recovery).
4. One agent's grants and credentials are invisible to and unusable by another agent.
"""

from __future__ import annotations

import asyncio
from unittest.mock import MagicMock
from uuid import uuid4

import pytest

from core.agents.base import BaseAgent
from core.agents.registry import AgentRegistry
from core.agents.schemas import AgentConfig, AgentOutput, TaskContext
from core.events.local_broker import LocalEventBroker
from core.security.execution_context import (
    ApprovalSource,
    TrustedExecutionRegistry,
    generate_action_fingerprint,
)
from core.tools.base import BaseTool
from core.tools.registry import ToolRegistry
from core.tools.schemas import RiskLevel, ToolContract, ToolResult
from nexus.application.execution import AsyncExecutionEngine
from nexus.application.hermes.core import HermesOrchestrator
from nexus.domain.tasks import Task, TaskState, Workflow, WorkflowState


class _ProtectedWriteTool(BaseTool):
    """High-risk tool requiring an explicit human approval grant."""

    @property
    def name(self) -> str:
        return "protected_patch_tool"

    @property
    def contract(self) -> ToolContract:
        return ToolContract(
            name=self.name,
            description="Requires human approval grant scoped to agent.",
            input_schema={"type": "object"},
            output_schema={"type": "object"},
            risk_level=RiskLevel.HIGH,
            requires_human_approval=True,
        )

    def _run(self, **kwargs) -> ToolResult:
        return ToolResult(success=True, data={"applied": True}, evidence="PATCH_OK")


class _DeterministicWorkerAgent(BaseAgent):
    """Test agent implementing BaseAgent.execute with deterministic domain steps."""

    def __init__(self, config: AgentConfig, broker: LocalEventBroker, tool_registry: ToolRegistry, fn):
        super().__init__(
            config=config,
            event_broker=broker,
            memory_manager=MagicMock(),
            perception_engine=MagicMock(),
            compound_engine=MagicMock(),
            tool_registry=tool_registry,
        )
        self._fn = fn

    async def execute(self, context: TaskContext) -> AgentOutput:
        return await self._fn(self, context)


@pytest.mark.asyncio
async def test_p2_criterion_1_two_agents_selected_and_run_parent_child_workflow():
    broker = LocalEventBroker()
    registry = AgentRegistry()
    tool_registry = ToolRegistry()

    async def architect_fn(agent: BaseAgent, ctx: TaskContext) -> AgentOutput:
        assert ctx.agent_id == "architect_agent"
        assert ctx.allowed_tools == ["code_ast_search"]
        return AgentOutput(
            task_id=ctx.task_id,
            success=True,
            result_data={"blueprint": "module_a -> module_b"},
        )

    async def builder_fn(agent: BaseAgent, ctx: TaskContext) -> AgentOutput:
        assert ctx.agent_id == "code_builder_agent"
        upstream = ctx.world_state.get("upstream_outputs", {})
        assert len(upstream) == 1
        parent_out = next(iter(upstream.values()))
        assert parent_out["blueprint"] == "module_a -> module_b"
        return AgentOutput(
            task_id=ctx.task_id,
            success=True,
            result_data={"patch_ready": True, "based_on": parent_out["blueprint"]},
        )

    arch_agent = _DeterministicWorkerAgent(
        AgentConfig(
            agent_id="architect_agent",
            name="Architect",
            role="Architect",
            domain="architecture",
            capabilities=["dag_planning"],
            tools=["code_ast_search"],
        ),
        broker,
        tool_registry,
        architect_fn,
    )
    build_agent = _DeterministicWorkerAgent(
        AgentConfig(
            agent_id="code_builder_agent",
            name="Builder",
            role="Builder",
            domain="engineering",
            capabilities=["patch_proposal"],
            tools=["sandbox_propose_patch"],
        ),
        broker,
        tool_registry,
        builder_fn,
    )
    registry.register(arch_agent)
    registry.register(build_agent)

    descriptors = registry.list_descriptors(only_healthy=True)
    assert len(descriptors) == 2

    hermes = HermesOrchestrator(agent_registry=registry, event_bus=broker)

    parent_task = Task(
        title="Analyze architecture",
        domain="architecture",
        required_capabilities=["dag_planning"],
        completion_criteria=["blueprint"],
    )
    child_task = Task(
        title="Propose patch from blueprint",
        parent_task_id=parent_task.id,
        dependencies=[parent_task.id],
        domain="engineering",
        required_capabilities=["patch_proposal"],
        completion_criteria=["patch_ready"],
    )
    wf = Workflow(tasks=[parent_task, child_task])

    result = await hermes.orchestrate_multi_agent_workflow(wf)
    assert result["status"] == WorkflowState.COMPLETED.value
    assert result["completion_verified"] is True
    assert parent_task.assigned_agent == "architect_agent"
    assert child_task.assigned_agent == "code_builder_agent"
    assert len(result["aggregated_evidence"]) == 2


@pytest.mark.asyncio
async def test_p2_criterion_2_agents_cannot_escalate_permissions_or_bypass_policy_gate():
    broker = LocalEventBroker()
    tool_registry = ToolRegistry()
    tool_registry.register(_ProtectedWriteTool())
    sec_registry = TrustedExecutionRegistry()
    exec_engine = AsyncExecutionEngine(tool_registry=tool_registry, security_registry=sec_registry)

    escalation_res = await exec_engine.execute_action(
        task_id="task-1",
        action_id="act-1",
        tool_name="protected_patch_tool",
        raw_arguments={"target": "app.py"},
        agent_id="architect_agent",
        allowed_tools=["code_ast_search"],
    )
    assert escalation_res.success is False
    assert escalation_res.evidence == "AGENT_TOOL_ESCALATION_BLOCKED"

    ro_agent = _DeterministicWorkerAgent(
        AgentConfig(
            agent_id="readonly_agent",
            name="ReadOnly",
            role="Auditor",
            domain="security",
            capabilities=["audit"],
            tools=["code_ast_search"],
        ),
        broker,
        tool_registry,
        lambda a, c: None,
    )
    direct_res = ro_agent.execute_tool_call("protected_patch_tool", {"target": "app.py"})
    assert direct_res["success"] is False
    assert direct_res["evidence"] == "AGENT_TOOL_ESCALATION_BLOCKED"

    no_grant_res = await exec_engine.execute_action(
        task_id="task-1",
        action_id="act-2",
        tool_name="protected_patch_tool",
        raw_arguments={"target": "app.py"},
        agent_id="code_builder_agent",
        allowed_tools=["protected_patch_tool"],
    )
    assert no_grant_res.success is False
    err_lower = (no_grant_res.error_message or "").lower()
    assert any(tok in err_lower for tok in ("approval", "grant", "policy", "trustedexecutioncontext"))


@pytest.mark.asyncio
async def test_p2_criterion_3_bounded_retries_deadlines_and_restart_recovery():
    broker = LocalEventBroker()
    registry = AgentRegistry()
    tool_registry = ToolRegistry()

    attempts = {"flaky": 0}

    async def flaky_fn(agent: BaseAgent, ctx: TaskContext) -> AgentOutput:
        attempts["flaky"] += 1
        if attempts["flaky"] == 1:
            return AgentOutput(task_id=ctx.task_id, success=False, error_message="Transient failure")
        return AgentOutput(task_id=ctx.task_id, success=True, result_data={"recovered": True})

    async def slow_fn(agent: BaseAgent, ctx: TaskContext) -> AgentOutput:
        await asyncio.sleep(0.25)
        return AgentOutput(task_id=ctx.task_id, success=True, result_data={"late": True})

    registry.register(
        _DeterministicWorkerAgent(
            AgentConfig(
                agent_id="worker_agent",
                name="Worker",
                role="Worker",
                domain="general",
                capabilities=["general_exec"],
                tools=[],
            ),
            broker,
            tool_registry,
            flaky_fn,
        )
    )
    registry.register(
        _DeterministicWorkerAgent(
            AgentConfig(
                agent_id="slow_agent",
                name="Slow",
                role="Slow",
                domain="slow_domain",
                capabilities=["slow_exec"],
                tools=[],
            ),
            broker,
            tool_registry,
            slow_fn,
        )
    )

    hermes = HermesOrchestrator(agent_registry=registry, event_bus=broker)

    retry_task = Task(
        title="Flaky recoverable task",
        domain="general",
        required_capabilities=["general_exec"],
        max_retries=2,
    )
    wf1 = Workflow(tasks=[retry_task])
    res1 = await hermes.orchestrate_multi_agent_workflow(wf1)
    assert res1["status"] == WorkflowState.COMPLETED.value
    assert retry_task.retry_count == 1
    assert retry_task.checkpoint["last_stage"] == "COMPLETED"

    parent_slow = Task(
        title="Slow parent",
        domain="slow_domain",
        required_capabilities=["slow_exec"],
        deadline_seconds=0.05,
        max_retries=0,
    )
    dependent_child = Task(
        title="Blocked child",
        parent_task_id=parent_slow.id,
        dependencies=[parent_slow.id],
        domain="general",
        required_capabilities=["general_exec"],
    )
    wf2 = Workflow(tasks=[parent_slow, dependent_child])
    res2 = await hermes.orchestrate_multi_agent_workflow(wf2)
    assert res2["status"] == WorkflowState.FAILED.value
    assert parent_slow.state == TaskState.FAILED
    assert "timed out" in (parent_slow.error_message or "")
    assert dependent_child.state == TaskState.BLOCKED

    interrupted_resumable = Task(
        title="Interrupted resumable",
        domain="general",
        required_capabilities=["general_exec"],
        state=TaskState.INTERRUPTED,
        max_retries=2,
        input_data={"resumable": True},
    )
    interrupted_non_resumable = Task(
        title="Interrupted non-resumable",
        domain="general",
        required_capabilities=["general_exec"],
        state=TaskState.RUNNING,
        max_retries=2,
        input_data={"resumable": False},
    )
    wf_restart = Workflow(tasks=[interrupted_resumable, interrupted_non_resumable])
    hermes._workflows[wf_restart.id] = wf_restart

    await hermes.recover_interrupted_workflows(auto_resume=True)
    assert interrupted_resumable.state == TaskState.COMPLETED
    assert interrupted_non_resumable.state == TaskState.FAILED


@pytest.mark.asyncio
async def test_p2_criterion_4_cross_agent_grant_and_credential_isolation():
    tool_registry = ToolRegistry()
    tool_registry.register(_ProtectedWriteTool())
    sec_registry = TrustedExecutionRegistry()
    exec_engine = AsyncExecutionEngine(tool_registry=tool_registry, security_registry=sec_registry)

    task_id = str(uuid4())
    action_id = str(uuid4())
    args = {"file": "config.py"}
    fp = generate_action_fingerprint(task_id, action_id, "protected_patch_tool", args)

    grant = sec_registry.issue_grant(
        tool_name="protected_patch_tool",
        task_id=task_id,
        action_id=action_id,
        fingerprint=fp,
        source=ApprovalSource.DASHBOARD_CONFIRMATION,
        agent_id="agent_a",
    )

    assert sec_registry.get_grant_for_agent(grant.grant_id, "agent_a") is not None
    assert sec_registry.get_grant_for_agent(grant.grant_id, "agent_b") is None
    assert len(sec_registry.list_grants_for_agent("agent_a")) == 1
    assert len(sec_registry.list_grants_for_agent("agent_b")) == 0

    stolen_res = await exec_engine.execute_action(
        task_id=task_id,
        action_id=action_id,
        tool_name="protected_patch_tool",
        raw_arguments=args,
        approval_grant_id=grant.grant_id,
        agent_id="agent_b",
        allowed_tools=["protected_patch_tool"],
    )
    assert stolen_res.success is False
    assert "Agent isolation violation" in (stolen_res.error_message or "")
    assert grant.is_consumed is False

    legit_res = await exec_engine.execute_action(
        task_id=task_id,
        action_id=action_id,
        tool_name="protected_patch_tool",
        raw_arguments=args,
        approval_grant_id=grant.grant_id,
        agent_id="agent_a",
        allowed_tools=["protected_patch_tool"],
    )
    assert legit_res.success is True
    assert grant.is_consumed is True
