import asyncio
import logging
from typing import Dict, List, Optional, Set

from .base import BaseAgent
from .exceptions import AgentInitializationError
from .schemas import AgentDescriptor, AgentState

logger = logging.getLogger(__name__)


class AgentRegistry:
    """
    Centralized registry managing instantiation, health lifecycle, canonical descriptors,
    and capability-based discovery of all active agents within AZARK OS.
    """

    def __init__(self):
        self._agents: Dict[str, BaseAgent] = {}

    def register(self, agent: BaseAgent) -> None:
        """Registers a new agent instance into the registry."""
        agent_id = agent.config.agent_id
        if agent_id in self._agents:
            raise AgentInitializationError(f"Agent with ID '{agent_id}' is already registered.")
        self._agents[agent_id] = agent
        logger.info(
            f"Agent '{agent_id}' registered successfully. "
            f"(Domain: {agent.config.domain}, Capabilities: {len(agent.config.capabilities)})"
        )

    def get_agent(self, agent_id: str) -> Optional[BaseAgent]:
        return self._agents.get(agent_id)

    def get_descriptor(self, agent_id: str) -> Optional[AgentDescriptor]:
        agent = self._agents.get(agent_id)
        if agent is None:
            return None
        state_val = agent.state.value if isinstance(agent.state, AgentState) else str(agent.state)
        return agent.config.to_descriptor(runtime_state=state_val)

    def list_descriptors(self, only_healthy: bool = False) -> List[AgentDescriptor]:
        descriptors: List[AgentDescriptor] = []
        for agent in self._agents.values():
            if only_healthy and agent.config.health != "HEALTHY":
                continue
            state_val = agent.state.value if isinstance(agent.state, AgentState) else str(agent.state)
            descriptors.append(agent.config.to_descriptor(runtime_state=state_val))
        return descriptors

    def update_health(self, agent_id: str, health: str) -> bool:
        agent = self._agents.get(agent_id)
        if agent is None:
            return False
        agent.config.health = health
        logger.info(f"Agent '{agent_id}' health updated to '{health}'.")
        return True

    def find_by_name(self, name: str) -> Optional[BaseAgent]:
        for agent in self._agents.values():
            if agent.config.name == name:
                return agent
        return None

    def get_agents_by_role(self, role: str) -> List[BaseAgent]:
        return [agent for agent in self._agents.values() if agent.config.role == role]

    def find_by_domain(self, domain: str) -> List[BaseAgent]:
        return [agent for agent in self._agents.values() if agent.config.domain == domain]

    def find_by_capability(self, capability: str) -> List[BaseAgent]:
        return [agent for agent in self._agents.values() if capability in agent.config.capabilities]

    def find_best_agent(
        self,
        domain: str,
        required_capabilities: List[str],
        exclude_agents: Optional[Set[str]] = None,
    ) -> Optional[BaseAgent]:
        """Discovers the best healthy agent matching domain and required capabilities."""
        excluded = exclude_agents or set()
        candidates = self.find_by_domain(domain) or self.find_by_domain("general")

        for agent in candidates:
            if agent.config.agent_id in excluded:
                continue
            if agent.config.health == "HEALTHY" and all(
                cap in agent.config.capabilities for cap in required_capabilities
            ):
                return agent

        for agent in self._agents.values():
            if agent.config.agent_id in excluded:
                continue
            if agent.config.health == "HEALTHY" and all(
                cap in agent.config.capabilities for cap in required_capabilities
            ):
                return agent
        return None

    def select_agents_for_capabilities(
        self,
        required_capabilities: List[str],
        domain: Optional[str] = None,
    ) -> List[BaseAgent]:
        pool = self.find_by_domain(domain) if domain else list(self._agents.values())
        return [
            agent
            for agent in pool
            if agent.config.health == "HEALTHY"
            and all(cap in agent.config.capabilities for cap in required_capabilities)
        ]

    async def start_all(self) -> None:
        tasks = [agent.start() for agent in self._agents.values()]
        await asyncio.gather(*tasks, return_exceptions=True)

    async def stop_all(self) -> None:
        tasks = [agent.stop() for agent in self._agents.values()]
        await asyncio.gather(*tasks, return_exceptions=True)
