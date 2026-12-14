import pytest
from unittest.mock import AsyncMock
from typing import Any

from nexus.application.gateway import NexusGateway
from core.agents.base import BaseAgent
from core.agents.schemas import AgentConfig

class MockWebOpsAgent(BaseAgent):
    def __init__(self):
        config = AgentConfig(
            agent_id="test-webops-01",
            name="Test WebOps Agent",
            role="WebOps",
            domain="web",
            capabilities=["web_ops"],
            tools=["browser_automation"]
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
        # First action: Navigate
        if not hasattr(self, 'navigated'):
            self.navigated = True
            return {
                "tool_name": "browser_automation", 
                "arguments": {"action": "navigate", "target": "https://azark.os"}
            }
        # Second action: Extract
        return {
            "tool_name": "browser_automation", 
            "arguments": {"action": "extract", "target": "h1.title"}
        }

@pytest.mark.asyncio
async def test_nexus_webops_full_cycle():
    gateway = NexusGateway()
    agent = MockWebOpsAgent()
    gateway.agent_registry.register(agent)
    
    # Execute Navigation
    result_nav = await gateway.submit(
        instruction="Go to azark.os",
        context_data={"requested_agent": "test-webops-01"}
    )
    assert result_nav.get("status") == "COMPLETED"
    nav_output = result_nav.get("results", [])[0].get("output", {})
    assert "Navigated to" in nav_output.get("result", "")
    
    # Execute Extraction
    result_ext = await gateway.submit(
        instruction="Extract the main title",
        context_data={"requested_agent": "test-webops-01"}
    )
    assert result_ext.get("status") == "COMPLETED"
    ext_output = result_ext.get("results", [])[0].get("output", {})
    assert "Mocked Title" in ext_output.get("result", "")

