import logging
from typing import Dict, Any

# Keep original imports for compatibility, even if unused by the new adapter logic
from core.memory.manager import AzarkMemoryManager
from plugins.manager import PluginManager
from core.llm.manager import LLMManager
from core.agents.base import AzarkAgent

# Import Nexus Gateway for legacy routing
from nexus.application.gateway import NexusGateway

logger = logging.getLogger("AZARK.Brain")

class AzarkBrain:
    """
    LEGACY COMPATIBILITY ADAPTER
    Formerly the central orchestrator. Now delegates routing to Nexus Gateway.
    Maintained to prevent breaking existing API and WebSocket connections during Sprint 01.
    """
    
    def __init__(self, memory=None, plugin_manager=None, llm=None):
        # Parameters made optional to prevent initialization errors if injected empty
        self.memory = memory
        self.plugin_manager = plugin_manager
        self.llm = llm
        self.event_bus = None
        self._agents: Dict[str, AzarkAgent] = {}
        
        # Initialize Nexus Gateway for legacy delegation
        self.nexus = NexusGateway()
        
    def initialize(self, event_bus) -> None:
        self.event_bus = event_bus
        logger.info("[LEGACY] CoreBrain Adapter initialized.")

    def shutdown(self) -> None:
        logger.info("[LEGACY] CoreBrain Adapter shutting down.")

    def register_agent(self, agent: AzarkAgent) -> None:
        """Legacy agent registration. Kept for old tests."""
        self._agents[agent.agent_id] = agent
        logger.info(f"[LEGACY] Agent registered in fallback registry: {agent.agent_id}")

    def _get_target_agent(self, agent_id: str) -> AzarkAgent:
        target = agent_id if agent_id != "auto" else "DeveloperAgent"
        if target not in self._agents:
            logger.warning(f"[LEGACY] Agent '{target}' not found. Falling back to DeveloperAgent.")
            target = "DeveloperAgent"
        return self._agents.get(target)

    async def process_user_instruction(self, instruction: str, target_agent: str = "auto", session_id: str = "api_default_session") -> str:
        """
        Routes a standard API request to Nexus Gateway.
        """
        logger.warning(f"[LEGACY] process_user_instruction called for '{target_agent}'. Delegating to Nexus.")
        
        context_data = {
            "requested_agent": target_agent,
            "session_id": session_id,
            "legacy_delegation": True
        }
        
        result = await self.nexus.submit(instruction=instruction, context_data=context_data)
        return str(result)

    async def stream_user_instruction(self, instruction: str, target_agent: str = "auto", session_id: str = "ws_default_session"):
        """
        Routes a streaming instruction to NexusGateway, forwarding live async chunks
        when supported or yielding the resolved execution response directly.
        """
        logger.info("[LEGACY] stream_user_instruction delegating '%s' to NexusGateway.", target_agent)

        context_data = {
            "requested_agent": target_agent,
            "session_id": session_id,
            "legacy_delegation": True,
            "streaming": True,
        }

        stream_fn = getattr(self.nexus, "stream", None)
        if callable(stream_fn):
            async for chunk in stream_fn(instruction=instruction, context_data=context_data):
                yield str(chunk)
            return

        result = await self.nexus.submit(instruction=instruction, context_data=context_data)
        if hasattr(result, "__aiter__"):
            async for chunk in result:
                yield str(chunk)
            return
        yield str(result)

# Added Alias to handle the import in api/server.py if it explicitly imports CoreBrain
CoreBrain = AzarkBrain
