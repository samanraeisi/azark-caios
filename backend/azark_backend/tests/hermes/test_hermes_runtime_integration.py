import pytest
from uuid import uuid4
from unittest.mock import AsyncMock, MagicMock

from nexus.application.hermes.core import HermesCore
from nexus.domain.cognitive import Context
from nexus.domain.tasks import WorkflowState
from core.llm import rahc_schemas
from core.agents.runtime_contract import (
    AgentRuntimeProtocol,
    AgentSession,
    AgentSessionStatus,
    AgentResult,
    AgentEvent,
)


class MockAgentRuntimeAdapter:
    """Mock implementation of AgentRuntimeProtocol for testing Hermes dispatch."""
    def __init__(self):
        self.start_session_called = False
        self.send_message_called = False
        self.inspect_result_called = False
        self.session_id = f"test-sess-{uuid4().hex[:6]}"

    async def capabilities(self):
        return MagicMock(protocol_version=1)

    async def start_session(self, task):
        self.start_session_called = True
        return AgentSession(
            task_id=task.task_id,
            session_id=self.session_id,
            workspace_dir=task.workspace_dir,
            status=AgentSessionStatus.ACTIVE
        )

    async def send_message(self, session_id, message):
        self.send_message_called = True

    async def stream_events(self, session_id):
        yield AgentEvent(
            session_id=session_id,
            event_type="agent.progress",
            payload={"content": "Analyzing repository files..."}
        )
        yield AgentEvent(
            session_id=session_id,
            event_type="agent.completed",
            payload={"summary": "Refactoring completed successfully"}
        )

    async def respond_permission(self, session_id, transport_request_id, approved, grant_id=None):
        pass

    async def cancel_session(self, session_id):
        pass

    async def inspect_result(self, session_id):
        self.inspect_result_called = True
        return AgentResult(
            session_id=session_id,
            success=True,
            summary="Refactoring completed successfully",
            modified_files=["app.py"]
        )


def _make_valid_routing_result(route: rahc_schemas.OperationalPath, provider: str, response: str = "", error: str = None) -> rahc_schemas.RoutingResult:
    return rahc_schemas.RoutingResult(
        selected_route=route,
        provider_used=provider,
        response=response,
        error=error,
        task_complexity=rahc_schemas.CognitiveComplexity.MEDIUM,
        task_impact=rahc_schemas.TaskImpact.MEDIUM,
        action_risk=rahc_schemas.ActionRisk.LOW,
        decision_rationale="Automated test route decision",
        resource_constraints=rahc_schemas.ResourceState.AVAILABLE,
        requires_human_approval=False,
        ev_score=0.95
    )


@pytest.fixture
def hermes_setup():
    agent_reg = MagicMock()
    exec_engine = MagicMock()
    event_bus = MagicMock()
    event_bus.publish = AsyncMock()
    model_router = MagicMock()
    adapter = MockAgentRuntimeAdapter()

    hermes = HermesCore(
        agent_registry=agent_reg,
        execution_engine=exec_engine,
        event_bus=event_bus,
        model_router=model_router,
        runtime_adapter=adapter
    )
    return hermes, model_router, adapter, event_bus


@pytest.mark.asyncio
async def test_hermes_dispatches_d2_to_agent_runtime(hermes_setup):
    hermes, model_router, adapter, event_bus = hermes_setup

    model_router.route_and_generate = AsyncMock(return_value=_make_valid_routing_result(
        route=rahc_schemas.OperationalPath.D2_FAST_MULTI,
        provider="qwen2.5-coder",
        response="Planning task..."
    ))

    context = Context(user_id=uuid4(), goal='Test Hermes Execution Goal')
    res = await hermes.process_request("Refactor user authentication service", context)

    assert res["status"] == WorkflowState.COMPLETED.value
    assert adapter.start_session_called is True
    assert adapter.send_message_called is True
    assert adapter.inspect_result_called is True

    task_res = res["results"][0]
    assert task_res["success"] is True
    assert "Refactoring completed successfully" in task_res["output"]["summary"]
    assert "app.py" in task_res["output"]["modified_files"]


@pytest.mark.asyncio
async def test_hermes_falls_back_to_llm_when_no_adapter():
    agent_reg = MagicMock()
    exec_engine = MagicMock()
    model_router = MagicMock()
    model_router.route_and_generate = AsyncMock(return_value=_make_valid_routing_result(
        route=rahc_schemas.OperationalPath.D1_FAST_SINGLE,
        provider="ollama",
        response="Direct conversational answer"
    ))

    hermes = HermesCore(
        agent_registry=agent_reg,
        execution_engine=exec_engine,
        model_router=model_router,
        runtime_adapter=None
    )

    context = Context(user_id=uuid4(), goal='Test Hermes Execution Goal')
    res = await hermes.process_request("What is Python?", context)

    assert res["status"] == WorkflowState.COMPLETED.value
    assert res["results"][0]["output"]["response"] == "Direct conversational answer"
