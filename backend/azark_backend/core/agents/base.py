import asyncio
import logging
from abc import ABC, abstractmethod
from typing import Optional, Dict, Any

from core.events.broker import RedisEventBroker
from nexus.domain.events import AzarkEvent, EventPriority
from core.memory.manager import MemoryManager
from core.world_model.state import WorldState
from core.perception.engine import PerceptionEngine
from core.learning.compound import CompoundEngine

# --- NEW: Tool Registry Import ---
from core.tools.registry import ToolRegistry

from .schemas import AgentConfig, AgentState, TaskContext, AgentOutput
from .exceptions import AgentExecutionError, AgentStateConflictError

logger = logging.getLogger(__name__)


class BaseAgent(ABC):
    """
    The abstract base class for all AZARK OS autonomous agents.
    Provides standard lifecycle management, event bus subscription, memory engine integration,
    Embodied Cognitive Loop (Perception), Compound Learning Loop, and Tool Execution Capabilities.
    """

    def __init__(
        self,
        config: AgentConfig,
        event_broker: RedisEventBroker,
        memory_manager: MemoryManager,
        perception_engine: PerceptionEngine,
        compound_engine: CompoundEngine,
        tool_registry: ToolRegistry  # <-- NEW: INJECTED TOOL REGISTRY
    ):
        self.config = config
        self.broker = event_broker
        self.memory_manager = memory_manager
        self.perception_engine = perception_engine
        self.compound_engine = compound_engine
        self.tool_registry = tool_registry

        self.current_world_state = WorldState()
        self.state: AgentState = AgentState.STOPPED
        self._execution_lock = asyncio.Lock()

    async def start(self) -> None:
        if self.state != AgentState.STOPPED:
            raise AgentStateConflictError(f"Agent {self.config.agent_id} is already running.")

        for event_topic in self.config.subscribed_events:
            self.broker.subscribe(event_topic, self._on_event_received)
            logger.debug(f"Agent '{self.config.agent_id}' subscribed to topic '{event_topic}'.")

        self.state = AgentState.IDLE
        logger.info(f"Agent '{self.config.agent_id}' started and transitioned to IDLE.")

    async def stop(self) -> None:
        self.state = AgentState.STOPPED
        logger.info(f"Agent '{self.config.agent_id}' has been STOPPED.")

    async def _on_event_received(self, event: AzarkEvent) -> None:
        if self.state == AgentState.STOPPED:
            logger.warning(f"Agent '{self.config.agent_id}' received an event while STOPPED. Ignoring.")
            return

        async with self._execution_lock:
            self.state = AgentState.BUSY
            await self._publish_lifecycle_event("azark.agent.started", event.trace_id, {"task": "acknowledged"})

            try:
                # 0. PERCEIVE THE WORLD
                logger.debug(f"[{self.config.agent_id}] Phase 0: Perceiving environment...")
                self.current_world_state = self.perception_engine.observe_environment(self.current_world_state)

                # 1. RETRIEVE HYBRID MEMORY
                logger.debug(f"[{self.config.agent_id}] Phase 1: Retrieving historical memory...")
                query_vector = event.data.get("embedding", [0.0] * 1536)
                query_text = str(event.data)
                focal_entity = event.data.get("entity_id")

                memory_result = await self.memory_manager.retrieve_hybrid_context(
                    agent_id=self.config.agent_id,
                    query_vector=query_vector,
                    query_text=query_text,
                    focal_entity_id=focal_entity
                )

                # 2. COMPOUND ENGINEERING
                logger.debug(f"[{self.config.agent_id}] Phase 2: Fetching Compounded Knowledge...")
                dynamic_guidelines = await self.compound_engine.generate_dynamic_guidelines()
                base_prompt = event.data.get("instruction", "No explicit instruction provided.")
                enriched_prompt = f"{base_prompt}\n{dynamic_guidelines}" if dynamic_guidelines else base_prompt
                try:
                    from core.skills import get_default_skill_registry
                    _skill_tier = str((self.config.metadata or {}).get("skill_tier") or "agent")
                    _skill_block = get_default_skill_registry().render_skill_block(
                        base_prompt,
                        tier=_skill_tier,
                        domain=self.config.domain,
                        max_skills=2,
                    )
                    if _skill_block:
                        enriched_prompt = f"{enriched_prompt}\n\n{_skill_block}"
                except Exception as _skill_exc:
                    logger.debug(f"[{self.config.agent_id}] Tiered skill injection skipped: {_skill_exc}")

                # 3. FORMULATE CONTEXT
                logger.debug(f"[{self.config.agent_id}] Phase 3: Formulating final Task Context...")
                task_context = TaskContext(
                    trace_id=event.trace_id,
                    prompt=enriched_prompt,
                    episodic_history=memory_result.episodic_records,
                    semantic_memories=[memory_result.semantic_record] if memory_result.semantic_record else [],
                    graph_subgraph=memory_result.graph_context.model_dump() if memory_result.graph_context else {},
                    world_state=self.current_world_state.model_dump()
                )

                # 4. EXECUTION (COGNITIVE LLM + TOOL CALLS)
                logger.debug(f"[{self.config.agent_id}] Phase 4: Executing Cognitive LLM reasoning...")
                output: AgentOutput = await self.execute(task_context)

                # 5. EMIT RESULTS
                if output.success:
                    await self._publish_lifecycle_event(
                        "azark.agent.completed",
                        event.trace_id,
                        {"result": output.result_data, "thought": output.thought_process}
                    )
                else:
                    raise AgentExecutionError(output.error_message or "Unknown execution failure.")

            except Exception as e:
                self.state = AgentState.ERROR
                logger.error(f"Agent '{self.config.agent_id}' execution failed: {str(e)}")
                await self._publish_lifecycle_event("azark.agent.failed", event.trace_id, {"error": str(e)})

            finally:
                if self.state != AgentState.STOPPED:
                    self.state = AgentState.IDLE

    def execute_tool_call(self, tool_name: str, parameters: Dict[str, Any], execution_context: Optional[Any] = None) -> Dict[str, Any]:
        """
        Helper method to be used by child classes during execution.
        Enforces agent-scoped tool allowlists before proxying to ToolRegistry.
        """
        if self.config.tools and tool_name not in self.config.tools:
            logger.warning(
                "[%s] SECURITY POLICY GATE: Blocked unauthorized tool invocation '%s'.",
                self.config.agent_id,
                tool_name,
            )
            return {
                "success": False,
                "data": None,
                "error": (
                    f"SECURITY POLICY GATE: Agent '{self.config.agent_id}' is not authorized "
                    f"to invoke tool '{tool_name}'."
                ),
                "evidence": "AGENT_TOOL_ESCALATION_BLOCKED",
            }

        logger.info(f"[{self.config.agent_id}] Requesting execution of tool: {tool_name}")
        result = self.tool_registry.execute_tool(tool_name, execution_context=execution_context, **parameters)

        return {
            "success": result.success,
            "data": result.data,
            "error": result.error_message,
            "evidence": result.evidence
        }

    async def _publish_lifecycle_event(self, event_type: str, trace_id: str, data: dict) -> None:
        lifecycle_event = AzarkEvent(
            type=event_type,
            source=f"agent:{self.config.agent_id}",
            trace_id=trace_id,
            priority=EventPriority.HIGH if "failed" in event_type else EventPriority.NORMAL,
            data={"agent_id": self.config.agent_id, "role": self.config.role, **data}
        )
        await self.broker.publish(lifecycle_event)

    @abstractmethod
    async def execute(self, context: TaskContext) -> AgentOutput:
        """
        Child agents implement this method.
        They can now access self.tool_registry.get_all_contracts() to inform the LLM,
        and use self.execute_tool_call() to interact with the system.
        """
        pass
# Backward compatibility alias
AzarkAgent = BaseAgent
