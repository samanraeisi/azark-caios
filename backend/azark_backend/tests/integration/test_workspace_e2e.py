import pytest
import os
import shutil
from uuid import uuid4
from unittest.mock import AsyncMock

from nexus.application.gateway import NexusGateway
from core.agents.base import BaseAgent
from core.agents.schemas import AgentConfig
from typing import Any

WORKSPACE_PATH = "./azark_workspace"

class MockDevAgent(BaseAgent):
    def __init__(self):
        config = AgentConfig(
            agent_id="test-dev-01",
            name="Test Developer",
            role="Developer",
            domain="general",
            capabilities=["basic_execution", "workspace_access"],
            tools=["workspace_tool"]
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
        # Explicitly instruct Hermes to use the workspace_tool for writing a file
        return {
            "tool_name": "workspace_tool", 
            "arguments": {
                "action": "write",
                "path": "test_output.txt",
                "content": "AZARK Workspace Active"
            }
        }

@pytest.fixture(autouse=True)
def cleanup_workspace():
    # Setup
    if os.path.exists(WORKSPACE_PATH):
        shutil.rmtree(WORKSPACE_PATH)
    yield
    # Teardown
    if os.path.exists(WORKSPACE_PATH):
        shutil.rmtree(WORKSPACE_PATH)

@pytest.mark.asyncio
async def test_nexus_workspace_full_cycle():
    gateway = NexusGateway()
    
    agent = MockDevAgent()
    gateway.agent_registry.register(agent)
    
    # Request Hermes to trigger the MockDevAgent which will use the workspace tool
    result = await gateway.submit(
        instruction="Write a test file to workspace.",
        context_data={"requested_agent": "test-dev-01"}
    )
    
    # Verify Hermes flow success
    assert result is not None
    assert result.get("status") == "COMPLETED"
    
    # Verify the physical file was actually written by the LocalWorkspaceAdapter
    written_file_path = os.path.join(WORKSPACE_PATH, "test_output.txt")
    assert os.path.exists(written_file_path)
    
    with open(written_file_path, "r", encoding="utf-8") as f:
        content = f.read()
        assert content == "AZARK Workspace Active"
