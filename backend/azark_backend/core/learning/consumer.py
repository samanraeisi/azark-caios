import logging
from typing import Any, Dict, List, Optional

from core.events.broker import RedisEventBroker
from nexus.domain.events import AzarkEvent
from core.evaluation.engine import EvaluationEngine
from core.learning.interfaces import LearningRuntimeProtocol, ReflectionEngineProtocol
from core.learning.schemas import LearningState, StructuredReflection


class LearningCycleConsumer:
    """
    The Event-Driven Consumer that triggers the Learning Engineering Loop.
    Listens to agent completion or failure events, orchestrates the Evaluation Engine
    to score performance, and conditionally triggers the Learning Runtime for extraction,
    validation, and consolidation.
    """

    def __init__(
        self,
        event_broker: RedisEventBroker,
        evaluation_engine: EvaluationEngine,
        learning_runtime: LearningRuntimeProtocol,
        reflection_engine: Optional[ReflectionEngineProtocol] = None,
    ):
        """
        Initializes the Learning Cycle Consumer.

        Args:
            event_broker: The Redis event broker to subscribe to system events.
            evaluation_engine: The engine responsible for scoring execution performance.
            learning_runtime: The runtime responsible for extracting, validating, and
                consolidating learnings.
            reflection_engine: Optional reflection engine producing a StructuredReflection.
        """
        self.broker = event_broker
        self.evaluation_engine = evaluation_engine
        self.learning_runtime = learning_runtime
        self.reflection_engine = reflection_engine
        self.logger = logging.getLogger("LearningConsumer")

    async def start(self) -> None:
        """
        Subscribes to the relevant agent lifecycle events to trigger the learning loop.
        """
        # Listen for successful or failed agent executions
        await self.broker.subscribe("azark.agent.completed", self._handle_execution_finished)
        await self.broker.subscribe("azark.agent.failed", self._handle_execution_finished)
        self.logger.info("Learning Cycle Consumer started and subscribed to agent events.")

    @staticmethod
    def _build_default_reflection(
        event: AzarkEvent,
        task_intent: str,
        evaluation_result: Any,
        event_data: Dict[str, Any],
    ) -> StructuredReflection:
        score = evaluation_result.score.composite_score
        failed_items: List[str] = []
        worked_items: List[str] = []
        if event.type == "azark.agent.failed":
            failed_items.append(str(event_data.get("error") or event.type))
        elif getattr(evaluation_result, "is_improvement_candidate", False):
            failed_items.append(f"composite_score_below_target:{score}")
        else:
            worked_items.append(f"composite_score:{score}")
        recommended_change = (
            str(event_data.get("recommended_change") or "").strip()
            or f"Review execution for {event.type} (score={score}/100) and improve reliability."
        )
        return StructuredReflection(
            what_happened=f"Event {event.type} completed with composite score {score}/100.",
            what_was_expected=task_intent,
            the_difference=f"Evaluation score {score}/100 triggered learning review.",
            why_it_happened=str(
                event_data.get("error")
                or event_data.get("reason")
                or "Sub-optimal evaluation score or execution failure."
            ),
            what_worked=worked_items,
            what_failed=failed_items,
            recommended_change=recommended_change,
        )

    async def _handle_execution_finished(self, event: AzarkEvent) -> None:
        """
        The master orchestrator for the Learning Loop when an execution ends.
        Evaluates performance and orchestrates learning extraction, validation,
        and consolidation when warranted.
        """
        event_type = event.type
        trace_id = str(event.trace_id)
        event_data: Dict[str, Any] = event.data if isinstance(event.data, dict) else {"payload": event.data}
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

                raw_tool_results = event_data.get("tool_results")
                tool_results = raw_tool_results if isinstance(raw_tool_results, list) else []
                if self.reflection_engine is not None:
                    reflection = await self.reflection_engine.reflect(
                        execution_event=event,
                        task_goal=task_intent,
                        tool_results=tool_results,
                    )
                else:
                    reflection = self._build_default_reflection(
                        event=event,
                        task_intent=task_intent,
                        evaluation_result=evaluation_result,
                        event_data=event_data,
                    )

                evidence_payload: Dict[str, Any] = {
                    "agent_id": agent_id,
                    "trace_id": trace_id,
                    "event_type": event_type,
                    "evaluation_score": evaluation_result.score.composite_score,
                    "is_improvement_candidate": evaluation_result.is_improvement_candidate,
                    "execution_payload": event_data,
                }

                extracted_artifacts = await self.learning_runtime.extract_learnings(
                    reflection=reflection,
                    trace_id=trace_id,
                    evidence_payload=evidence_payload,
                )

                validated_artifacts = []
                for artifact in extracted_artifacts:
                    checked = await self.learning_runtime.validate_learning(artifact)
                    if checked.state == LearningState.VALIDATED:
                        validated_artifacts.append(checked)

                if validated_artifacts:
                    await self.learning_runtime.consolidate_knowledge(validated_artifacts)

                self.logger.info(
                    f"[LEARNING LOOP] Successfully processed learning extraction for {trace_id} "
                    f"(extracted={len(extracted_artifacts)}, validated={len(validated_artifacts)})."
                )
            else:
                self.logger.info(f"[{agent_id}] Execution met high-performance standards. Skipping learning extraction.")

        except Exception as e:
            self.logger.error(f"[LEARNING LOOP] Failed during processing for Trace ID {trace_id}: {str(e)}")