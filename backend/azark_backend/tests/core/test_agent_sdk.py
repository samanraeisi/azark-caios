"""
Real-subsystem lifecycle verification for AZARK BaseAgent & AgentRegistry.
Uses real LocalEventBroker, MemoryManager, PerceptionEngine, CompoundEngine, and ToolRegistry.
"""

from __future__ import annotations

import uuid
import pytest

from core.agents.base import BaseAgent
from core.agents.registry import AgentRegistry
from core.agents.schemas import AgentConfig, AgentOutput, AgentState, TaskContext
from core.events.local_broker import LocalEventBroker
from core.learning.ci_feedback import PersistentLearningRepository
from core.learning.compound import CompoundEngine
from core.memory.fallbacks import (
    InMemoryEpisodicMemory,
    InMemoryGraphMemory,
    InMemorySemanticMemory,
)
from core.memory.manager import MemoryManager
from core.perception.engine import PerceptionEngine
from core.tools.registry import ToolRegistry
from nexus.domain.events import AzarkEvent


class AnalyticalProbeAgent(BaseAgent):
    """Concrete BaseAgent implementation verifying end-to-end cognitive execution."""

    async def execute(self, context: TaskContext) -> AgentOutput:
        return AgentOutput(
            task_id=context.task_id,
            success=True,
            result_data={"analysis": f"Processed: {context.prompt}"},
            thought_process="Executed real cognitive pipeline.",
        )


@pytest.mark.asyncio
async def test_agent_lifecycle_and_execution():
    """Validates full agent lifecycle using real event broker, memory manager, perception, and learning subsystems."""
    broker = LocalEventBroker()
    emitted_events: list[AzarkEvent] = []
    broker.subscribe("azark.agent.started", emitted_events.append)
    broker.subscribe("azark.agent.completed", emitted_events.append)
    broker.subscribe("azark.agent.failed", emitted_events.append)

    memory_manager = MemoryManager(
        episodic_db=InMemoryEpisodicMemory(),
        semantic_db=InMemorySemanticMemory(),
        graph_db=InMemoryGraphMemory(),
        event_broker=broker,
    )
    perception_engine = PerceptionEngine()
    learning_repo = PersistentLearningRepository()
    compound_engine = CompoundEngine(repository=learning_repo)
    tool_registry = ToolRegistry()

    config = AgentConfig(
        agent_id="test-agent-001",
        name="Test Analytical Agent",
        role="Analyst",
        subscribed_events=["test.trigger.analysis"],
    )

    agent = AnalyticalProbeAgent(
        config=config,
        event_broker=broker,
        memory_manager=memory_manager,
        perception_engine=perception_engine,
        compound_engine=compound_engine,
        tool_registry=tool_registry,
    )

    registry = AgentRegistry()
    registry.register(agent)
    assert agent.state == AgentState.STOPPED

    await registry.start_all()
    assert agent.state == AgentState.IDLE

    test_trace_id = uuid.uuid4()
    trigger_event = AzarkEvent(
        type="test.trigger.analysis",
        source="system.test",
        trace_id=test_trace_id,
        data={"instruction": "Analyze real subsystem output"},
    )

    await broker.publish(trigger_event)

    assert agent.state == AgentState.IDLE
    assert len(emitted_events) == 2
    assert emitted_events[0].type == "azark.agent.started"
    assert emitted_events[0].trace_id == test_trace_id
    assert emitted_events[1].type == "azark.agent.completed"
    assert emitted_events[1].trace_id == test_trace_id
    assert "Analyze real subsystem output" in emitted_events[1].data["result"]["analysis"]
