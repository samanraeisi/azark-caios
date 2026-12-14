import logging
from typing import Any, Dict

from core.events.broker import RedisEventBroker
from nexus.domain.events import AzarkEvent
from core.evaluation.engine import EvaluationEngine
from core.learning.interfaces import LearningRuntimeProtocol

class LearningCycleConsumer:
    """
    The Event-Driven Consumer that triggers the Learning Engineering Loop.
    Listens to agent completion or failure events, orchestrates the Evaluation Engine
    to score performance, and conditionally triggers the Learning Runtime for extraction
    and consolidation.
    """

    def __init__(
        self, 
        event_broker: RedisEventBroker,
        evaluation_engine: EvaluationEngine,
        learning_runtime: LearningRuntimeProtocol
    ):
        """
        Initializes the Learning Cycle Consumer.

        Args:
            event_broker: The Redis event broker to subscribe to system events.
            evaluation_engine: The engine responsible for scoring execution performance.
            learning_runtime: The runtime responsible for processing and consolidating learnings.
        """
        self.broker = event_broker
        self.evaluation_engine = evaluation_engine
        self.learning_runtime = learning_runtime
        self.logger = logging.getLogger("LearningConsumer")

    async def start(self) -> None:
        """
        Subscribes to the relevant agent lifecycle events to trigger the learning loop.
        """
        # Listen for successful or failed agent executions
        await self.broker.subscribe("azark.agent.completed", self._handle_execution_finished)
        await self.broker.subscribe("azark.agent.failed", self._handle_execution_finished)
        self.logger.info("Learning Cycle Consumer started and subscribed to agent events.")

    async def _handle_execution_finished(self, event: AzarkEvent) -> None:
        """
        The master orchestrator for the Learning Loop when an execution ends.
        Evaluates performance and orchestrates learning extraction when warranted.
        """
        event_type = event.type
        trace_id = event.trace_id
        event_data: Dict[str, Any] = event.data
        agent_id = event_data.get("agent_id", "unknown_agent")

        self.logger.info(f"[{agent_id}] [LEARNING LOOP] Initiated for Trace ID: {trace_id} (Event: {event_type})")

        try:
            # 1. Parse execution data and context from the event payload
            task_intent = event_data.get("instruction", event_data.get("task", "Unknown Task Goal"))

            # 2. Phase 09: Evaluation Engine (Scoring Performance)
            self.logger.debug(f"[{trace_id}] Triggering Evaluation Engine...")
            evaluation_result = await self.evaluation_engine.evaluate_execution(
                trace_id=trace_id,
                agent_id=agent_id,
                task_intent=task_intent,
                execution_data=event_data
            )

            self.logger.info(
                f"[{agent_id}] Performance Evaluated. "
                f"Composite Score: {evaluation_result.score.composite_score}/100 | "
                f"Improvement Candidate: {evaluation_result.is_improvement_candidate}"
            )

            # 3. Conditional Learning & Reflection Loop
            if evaluation_result.is_improvement_candidate or event_type == "azark.agent.failed":
                self.logger.info(f"[{agent_id}] Triggering Learning Runtime due to sub-optimal score or failure.")

                # Pass evaluation insights along with execution evidence to the Learning Runtime
                await self.learning_runtime.process_execution_result(
                    agent_id=agent_id,
                    trace_id=trace_id,
                    execution_payload=event_data,
                    evaluation_score=evaluation_result.score.composite_score
                )
                
                self.logger.info(f"[LEARNING LOOP] Successfully processed learning extraction for {trace_id}.")
            else:
                self.logger.info(f"[{agent_id}] Execution met high-performance standards. Skipping learning extraction.")

        except Exception as e:
            self.logger.error(f"[LEARNING LOOP] Failed during processing for Trace ID {trace_id}: {str(e)}")