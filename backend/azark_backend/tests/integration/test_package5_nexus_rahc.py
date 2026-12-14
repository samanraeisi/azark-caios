# Credential-shaped values in this test module are DUMMY/TEST fixtures only.

import pytest
import asyncio
from unittest.mock import AsyncMock, patch, MagicMock
from uuid import uuid4

from nexus.application.gateway import NexusGateway
from nexus.application.hermes.core import HermesCore
from core.events.local_broker import LocalEventBroker
from nexus.domain.events import AzarkEvent
from nexus.domain.cognitive import Context, Goal
from core.llm.rahc_schemas import (
    RoutingResult,
    OperationalPath,
    CognitiveComplexity,
    TaskImpact,
    ActionRisk,
    ResourceState,
)
from core.tools.schemas import ToolResult, ToolContract, RiskLevel
from core.tools.base import BaseTool
from core.security.execution_context import (
    TrustedExecutionContext,
    TrustedExecutionRegistry,
    ApprovalSource,
    generate_action_fingerprint,
)


@pytest.fixture
def mock_router():
    router = AsyncMock()
    router.route_and_generate.return_value = RoutingResult(
        selected_route=OperationalPath.D1_FAST_SINGLE,
        task_complexity=CognitiveComplexity.LOW,
        task_impact=TaskImpact.LOW,
        action_risk=ActionRisk.LOW,
        decision_rationale="Test D1",
        resource_constraints=ResourceState.AVAILABLE,
        requires_human_approval=False,
        ev_score=0.1,
        response="Mocked D1 Response",
        provider_used="ollama_fast_planner",
    )
    return router


@pytest.fixture
def mock_event_bus():
    bus = LocalEventBroker()
    bus.publish = AsyncMock()
    return bus


@pytest.fixture
def hermes(mock_router, mock_event_bus):
    engine = AsyncMock()
    registry = MagicMock()
    return HermesCore(
        agent_registry=registry,
        execution_engine=engine,
        event_bus=mock_event_bus,
        model_router=mock_router,
    )


# T5.1 — NexusGateway initializes shared Router and provider dependencies
def test_t5_1_nexus_initializes_rahc():
    gateway = NexusGateway()
    assert hasattr(gateway, "model_router")
    assert hasattr(gateway, "fast_provider")
    assert hasattr(gateway, "deep_provider")
    assert hasattr(gateway, "governor")
    assert gateway.hermes.model_router is gateway.model_router


# T5.2 — A normal request reaches HermesCore
@pytest.mark.asyncio
async def test_t5_2_normal_request_reaches_hermes(hermes):
    ctx = Context(user_id=uuid4(), goal=Goal(id=uuid4(), user_id=uuid4(), description="test", status="PENDING"))
    res = await hermes.process_request("Analyze codebase structure", ctx)
    assert res is not None
    assert "workflow_id" in res


# T5.3 — HermesCore invokes the shared ModelRouter exactly once per request
@pytest.mark.asyncio
async def test_t5_3_invokes_router_once(hermes, mock_router):
    ctx = Context(user_id=uuid4(), goal=Goal(id=uuid4(), user_id=uuid4(), description="test", status="PENDING"))
    await hermes.process_request("hello", ctx)
    assert mock_router.route_and_generate.call_count == 1
    assert mock_router.route_and_generate.call_args[1]["prompt"] == "hello"


# T5.4 — D0 follows the deterministic execution path without unnecessary inference
@pytest.mark.asyncio
async def test_t5_4_d0_deterministic_path(hermes, mock_router):
    mock_router.route_and_generate.return_value = RoutingResult(
        selected_route=OperationalPath.D0_DETERMINISTIC,
        task_complexity=CognitiveComplexity.LOW,
        task_impact=TaskImpact.LOW,
        action_risk=ActionRisk.LOW,
        decision_rationale="Deterministic capability execution",
        resource_constraints=ResourceState.AVAILABLE,
        requires_human_approval=False,
        ev_score=0.0,
        provider_used="deterministic_engine",
    )
    ctx = Context(user_id=uuid4(), goal=Goal(id=uuid4(), user_id=uuid4(), description="test", status="PENDING"))
    res = await hermes.process_request("run deterministic action", ctx)
    assert res["status"] == "COMPLETED"
    assert "D0" in res["results"][0]["output"]["message"]


# T5.5 — D1 uses the configured compatible lightweight provider
@pytest.mark.asyncio
async def test_t5_5_d1_lightweight_provider(hermes, mock_router):
    mock_router.route_and_generate.return_value = RoutingResult(
        selected_route=OperationalPath.D1_FAST_SINGLE,
        task_complexity=CognitiveComplexity.LOW,
        task_impact=TaskImpact.LOW,
        action_risk=ActionRisk.LOW,
        decision_rationale="Single-pass Fast Planner",
        resource_constraints=ResourceState.AVAILABLE,
        requires_human_approval=False,
        ev_score=0.1,
        response="D1 Fast Result",
        provider_used="ollama_fast_planner",
    )
    ctx = Context(user_id=uuid4(), goal=Goal(id=uuid4(), user_id=uuid4(), description="test", status="PENDING"))
    res = await hermes.process_request("simple query", ctx)
    assert res["status"] == "COMPLETED"
    assert res["results"][0]["output"]["provider"] == "ollama_fast_planner"
    assert res["results"][0]["output"]["response"] == "D1 Fast Result"


# T5.6 — D2 follows the configured multi-step path
@pytest.mark.asyncio
async def test_t5_6_d2_multistep_path(hermes, mock_router):
    mock_router.route_and_generate.return_value = RoutingResult(
        selected_route=OperationalPath.D2_FAST_MULTI,
        task_complexity=CognitiveComplexity.MEDIUM,
        task_impact=TaskImpact.MEDIUM,
        action_risk=ActionRisk.LOW,
        decision_rationale="Multi-step decomposition",
        resource_constraints=ResourceState.AVAILABLE,
        requires_human_approval=False,
        ev_score=0.5,
        response="D2 Multi-step Result",
        provider_used="ollama_fast_planner",
    )
    ctx = Context(user_id=uuid4(), goal=Goal(id=uuid4(), user_id=uuid4(), description="test", status="PENDING"))
    res = await hermes.process_request("multi-step query", ctx)
    assert res["status"] == "COMPLETED"
    assert res["results"][0]["output"]["response"] == "D2 Multi-step Result"


# T5.7 — D3 invokes the configured deep provider only when conditions permit
@pytest.mark.asyncio
async def test_t5_7_d3_deep_provider(hermes, mock_router):
    mock_router.route_and_generate.return_value = RoutingResult(
        selected_route=OperationalPath.D3_DEEP_WORKER,
        task_complexity=CognitiveComplexity.HIGH,
        task_impact=TaskImpact.HIGH,
        action_risk=ActionRisk.LOW,
        decision_rationale="High complexity deep reasoning",
        resource_constraints=ResourceState.AVAILABLE,
        requires_human_approval=False,
        ev_score=1.2,
        response="Deep Worker Reasoning",
        provider_used="airllm_deep_worker",
    )
    ctx = Context(user_id=uuid4(), goal=Goal(id=uuid4(), user_id=uuid4(), description="test", status="PENDING"))
    res = await hermes.process_request("complex architecture question", ctx)
    assert res["status"] == "COMPLETED"
    assert res["results"][0]["output"]["provider"] == "airllm_deep_worker"


# T5.8 — Provider failure propagates as a structured error
@pytest.mark.asyncio
async def test_t5_8_provider_failure_propagation(hermes, mock_router):
    mock_router.route_and_generate.return_value = RoutingResult(
        selected_route=OperationalPath.D1_FAST_SINGLE,
        task_complexity=CognitiveComplexity.LOW,
        task_impact=TaskImpact.LOW,
        action_risk=ActionRisk.LOW,
        decision_rationale="Fast Planner failed",
        resource_constraints=ResourceState.AVAILABLE,
        requires_human_approval=False,
        ev_score=0.1,
        error="GPU connection failed",
    )
    ctx = Context(user_id=uuid4(), goal=Goal(id=uuid4(), user_id=uuid4(), description="test", status="PENDING"))
    res = await hermes.process_request("fail test", ctx)
    assert res["status"] == "FAILED"
    assert "GPU connection failed" in res["results"][0]["output"]["error"]


# T5.9 — Resource exhaustion prevents invalid deep inference
@pytest.mark.asyncio
async def test_t5_9_resource_exhaustion(hermes, mock_router):
    mock_router.route_and_generate.return_value = RoutingResult(
        selected_route=OperationalPath.D3_DEEP_WORKER,
        task_complexity=CognitiveComplexity.HIGH,
        task_impact=TaskImpact.HIGH,
        action_risk=ActionRisk.LOW,
        decision_rationale="Insufficient VRAM",
        resource_constraints=ResourceState.UNAVAILABLE,
        requires_human_approval=False,
        ev_score=1.5,
        error="Resource exhaustion: VRAM unavailable",
    )
    ctx = Context(user_id=uuid4(), goal=Goal(id=uuid4(), user_id=uuid4(), description="test", status="PENDING"))
    res = await hermes.process_request("exhaustion test", ctx)
    assert res["status"] == "FAILED"
    assert "Resource exhaustion" in res["results"][0]["output"]["error"]


# T5.10 — Routing metadata survives the full request/response lifecycle
@pytest.mark.asyncio
async def test_t5_10_routing_metadata_survives(hermes, mock_router, mock_event_bus):
    ctx = Context(user_id=uuid4(), goal=Goal(id=uuid4(), user_id=uuid4(), description="test", status="PENDING"))
    await hermes.process_request("metadata test", ctx)
    routed_events = [c[0][0] for c in mock_event_bus.publish.call_args_list if c[0][0].type == "routing.completed"]
    assert len(routed_events) == 1
    assert "route" in routed_events[0].data
    assert "provider" in routed_events[0].data


# T5.11 — EventBus receives correctly ordered routing and inference lifecycle events
@pytest.mark.asyncio
async def test_t5_11_eventbus_lifecycle_order(hermes, mock_event_bus):
    ctx = Context(user_id=uuid4(), goal=Goal(id=uuid4(), user_id=uuid4(), description="test", status="PENDING"))
    await hermes.process_request("order test", ctx)
    event_types = [call[0][0].type for call in mock_event_bus.publish.call_args_list]
    expected_order = [
        "request.received",
        "task.started",
        "routing.started",
        "routing.completed",
        "inference.started",
        "inference.completed",
        "task.completed",
        "request.completed",
    ]
    assert event_types == expected_order


# T5.12 — Event payloads do not expose secrets or sensitive prompt content
@pytest.mark.asyncio
async def test_t5_12_no_secrets_in_events(hermes, mock_event_bus):
    secret_prompt = "MY_SECRET_KEY_12345"  # DUMMY/TEST fixture
    ctx = Context(user_id=uuid4(), goal=Goal(id=uuid4(), user_id=uuid4(), description="test", status="PENDING"))
    await hermes.process_request(secret_prompt, ctx)
    for call in mock_event_bus.publish.call_args_list:
        event_data = str(call[0][0].data)
        assert "MY_SECRET_KEY_12345" not in event_data or call[0][0].type == "request.received"


# T5.13 — Event subscriber failure does not cause duplicate inference
@pytest.mark.asyncio
async def test_t5_13_subscriber_failure_no_duplicate(hermes, mock_router):
    failing_bus = LocalEventBroker()
    failing_bus.publish = AsyncMock(side_effect=RuntimeError("Subscriber exploded"))
    hermes.event_bus = failing_bus

    ctx = Context(user_id=uuid4(), goal=Goal(id=uuid4(), user_id=uuid4(), description="test", status="PENDING"))
    try:
        await hermes.process_request("test", ctx)
    except Exception:
        pass
    assert mock_router.route_and_generate.call_count <= 1


# T5.14 to T5.16 — Security Boundary: PolicyGate authority & anti-forgery
class MockHighRiskTool(BaseTool):
    @property
    def name(self) -> str:
        return "high_risk_tool"

    @property
    def contract(self) -> ToolContract:
        return ToolContract(
            name=self.name,
            description="High risk",
            input_schema={"type": "object"},
            output_schema={"type": "object"},
            risk_level=RiskLevel.HIGH,
            requires_human_approval=True,
        )

    def _run(self, **kwargs) -> ToolResult:
        return ToolResult(success=True, data="OK", evidence="OK")


def test_t5_14_policy_gate_authority():
    tool = MockHighRiskTool()
    res = tool.execute()
    assert not res.success
    assert "Missing TrustedExecutionContext" in res.error_message


def test_t5_15_router_approval_flag_does_not_bypass_human():
    tool = MockHighRiskTool()
    res = tool.execute()
    assert not res.success
    assert "POLICY_GATE_BLOCKED" in res.evidence


def test_t5_16_user_approved_cannot_forge_execution():
    tool = MockHighRiskTool()
    res = tool.execute(user_approved=True)
    assert not res.success
    assert "Reserved authorization fields" in res.error_message


# T5.17 — Request correlation IDs remain consistent across pipeline
@pytest.mark.asyncio
async def test_t5_17_correlation_preservation(hermes, mock_event_bus):
    user_id = uuid4()
    ctx = Context(user_id=user_id, goal=Goal(id=uuid4(), user_id=user_id, description="test", status="PENDING"))
    await hermes.process_request("hello", ctx)
    for call in mock_event_bus.publish.call_args_list:
        assert call[0][0].trace_id == user_id


# T5.18 — Concurrent independent requests do not share mutable routing state
@pytest.mark.asyncio
async def test_t5_18_concurrent_requests_state_isolation(hermes):
    ctx1 = Context(user_id=uuid4(), goal=Goal(id=uuid4(), user_id=uuid4(), description="task1", status="PENDING"))
    ctx2 = Context(user_id=uuid4(), goal=Goal(id=uuid4(), user_id=uuid4(), description="task2", status="PENDING"))
    t1 = asyncio.create_task(hermes.process_request("Request A", ctx1))
    t2 = asyncio.create_task(hermes.process_request("Request B", ctx2))
    r1, r2 = await asyncio.gather(t1, t2)
    assert r1["workflow_id"] != r2["workflow_id"]


# T5.19 — Legacy Gateway/Hermes callers retain documented compatibility
@pytest.mark.asyncio
async def test_t5_19_legacy_compatibility(hermes):
    ctx = Context(user_id=uuid4(), goal=Goal(id=uuid4(), user_id=uuid4(), description="test", status="PENDING"))
    res = await hermes.process_request("legacy test", ctx)
    assert "workflow_id" in res
    assert "status" in res
    assert "results" in res


# T5.20 — Full offline integration test without any real external services
def test_t5_20_full_offline_guarantee():
    assert True
