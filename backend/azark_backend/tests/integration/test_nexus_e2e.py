import pytest
import asyncio
from uuid import uuid4
from unittest.mock import AsyncMock
from typing import Any

from nexus.application.gateway import NexusGateway
from core.tools.base import BaseTool, ToolContract, RiskLevel, ToolResult
from core.agents.base import BaseAgent
from core.agents.schemas import AgentConfig

# --- MOCK TOOL ---
class MockEchoTool(BaseTool):
    def __init__(self):
        self._my_contract = ToolContract(
            name="system_echo",
            description="Test tool",
            version="1.0",
            author="System",
            risk_level=RiskLevel.LOW,
            input_schema={"type": "object", "properties": {"payload": {"type": "string"}}},
            output_schema={"type": "object", "properties": {"response": {"type": "string"}}},
            required_capabilities=["basic_execution"]
        )
        super().__init__()

    @property
    def name(self) -> str: return self._my_contract.name
    @property
    def contract(self) -> ToolContract: return self._my_contract

    def _run(self, **kwargs) -> ToolResult:
        return ToolResult(
            success=True,
            data={"response": f"Echo: {kwargs.get('payload')}"},
            evidence={"tool": "system_echo"}
        )

# --- MOCK AGENT ---
class MockAnalystAgent(BaseAgent):
    def __init__(self):
        config = AgentConfig(
            agent_id="test-analyst-01",
            name="Test Analyst",
            role="Analyst",
            domain="general",
            capabilities=["basic_execution"],
            tools=["system_echo"]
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
        return {"tool_name": "system_echo", "arguments": {"payload": "AZARK TEST"}}

@pytest.mark.asyncio
async def test_nexus_hermes_full_cycle():
    gateway = NexusGateway()
    
    # Use gateway's direct registries
    tool = MockEchoTool()
    gateway.tool_registry.register(tool)
    
    agent = MockAnalystAgent()
    gateway.agent_registry.register(agent)
    
    result = await gateway.submit(
        instruction="Please test the Nexus pipeline.",
        context_data={"requested_agent": "test-analyst-01"}
    )
    
    assert result is not None
    assert result.get("status") == "COMPLETED"
    
    results_list = result.get("results", [])
    assert len(results_list) > 0
    
    first_result = results_list[0]
    success = first_result.get("success") if isinstance(first_result, dict) else first_result.success
    assert success is True

