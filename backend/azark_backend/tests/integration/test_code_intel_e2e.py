import pytest
from unittest.mock import AsyncMock
from typing import Any

from nexus.application.gateway import NexusGateway
from core.agents.base import BaseAgent
from core.agents.schemas import AgentConfig

class MockArchitectAgent(BaseAgent):
    def __init__(self):
        config = AgentConfig(
            agent_id="test-architect-01",
            name="Test Architect",
            role="Architect",
            domain="general",
            capabilities=["code_analysis"],
            tools=["code_intelligence"]
        )
        super().__init__(
            config=config,
            event_broker=AsyncMock(),
            memory_manager=AsyncMock(),
            perception_engine=AsyncMock(),
            compound_engine=AsyncMock(),
            tool_registry=AsyncMock()
        )
    async def _setup(self) -> None: pass
    async def _teardown(self) -> None: pass
    async def process_task(self, context) -> Any: pass
    
    async def execute(self, *args, **kwargs):
        # Instruct Hermes to use the code_intelligence tool to find a known symbol
        return {
            "tool_name": "code_intelligence", 
            "arguments": {
                "action": "find_symbol",
                "target": "NexusGateway"
            }
        }

@pytest.mark.asyncio
async def test_nexus_code_intel_full_cycle():
    gateway = NexusGateway()
    agent = MockArchitectAgent()
    gateway.agent_registry.register(agent)
    
    result = await gateway.submit(
        instruction="Where is the NexusGateway defined?",
        context_data={"requested_agent": "test-architect-01"}
    )
    
    assert result is not None
    assert result.get("status") == "COMPLETED"
    
    results_list = result.get("results", [])
    assert len(results_list) > 0
    
    first_result = results_list[0]
    success = first_result.get("success") if isinstance(first_result, dict) else first_result.success
    assert success is True
    
    # Verify the symbol was found
    data = first_result.get("output", {}) if isinstance(first_result, dict) else getattr(first_result, "output", {})
    assert "NexusGateway" in data.get("result", "")
    assert "gateway.py" in data.get("result", "")

