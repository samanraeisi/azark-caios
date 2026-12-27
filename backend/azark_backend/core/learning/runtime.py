import inspect
import logging
import json
from typing import Any, Dict, List, Optional

from core.learning.interfaces import LearningRuntimeProtocol
from core.learning.schemas import (
    StructuredReflection, 
    LearningArtifact, 
    LearningType, 
    ConfidenceLevel, 
    LearningState
)
from core.llm.base import BaseLLMProvider
from core.memory.manager import MemoryManager
from core.memory.schemas import EpisodicRecord
from core.security.redaction import redact_sensitive_data


class LearningRuntime(LearningRuntimeProtocol):
    """
    The Concrete Implementation of the Learning Engineering Runtime.
    Orchestrates the transformation of temporary Reflections into permanent, 
    evidence-backed Engineering Capital (Knowledge).
    """

    def __init__(
        self,
        llm_provider: BaseLLMProvider,
        memory_manager: Optional[MemoryManager] = None,
        repository: Optional[Any] = None,
    ):
        self.llm_provider = llm_provider
        self.memory_manager = memory_manager
        self.repository = repository
        self.logger = logging.getLogger("LearningRuntime")

    async def extract_learnings(
        self, 
        reflection: StructuredReflection, 
        trace_id: str, 
        evidence_payload: Dict[str, Any]
    ) -> List[LearningArtifact]:
        """
        Parses a StructuredReflection to identify if actionable Knowledge was generated.
        """
        self.logger.info(f"Extracting learnings for Trace ID: {trace_id}")
        
        # If the Reflection Engine found nothing to change, we skip learning.
        if not reflection.recommended_change or str(reflection.recommended_change).strip().lower() == "none":
            self.logger.debug("No actionable recommendation in reflection. Skipping extraction.")
            return []

        # 1. Build context for the LLM to formalize the extraction
        extraction_prompt = self._build_extraction_prompt(reflection)
        
        try:
            # 2. Ask LLM to categorize the learning and define the exact inference
            raw_response = await self.llm_provider.generate_response(
                system_prompt=(
                    "You are the Extraction Module of a Self-Improving OS. "
                    "Convert the provided reflection into a formal Learning Rule or Pattern. "
                    "You MUST output valid JSON strictly matching the requested schema."
                ),
                context=extraction_prompt
            )
            
            parsed_data = json.loads(raw_response) if isinstance(raw_response, str) else raw_response
            
            # 3. Construct the Artifact (Base State: EXTRACTED)
            artifact = LearningArtifact(
                type=LearningType(parsed_data.get("type", "PATTERN").upper()),
                source_execution_trace_id=trace_id,
                observation=reflection.the_difference,
                inference=parsed_data.get("inference", reflection.why_it_happened),
                recommended_action=reflection.recommended_change,
                context={"expected_outcome": reflection.what_was_expected},
                evidence=evidence_payload,
                confidence=ConfidenceLevel.OBSERVED,
                state=LearningState.EXTRACTED
            )
            
            self.logger.info(f"Extracted Artifact [{artifact.id}] of type {artifact.type.value}")
            return [artifact]
            
        except Exception as e:
            self.logger.error(f"Failed to extract learning: {str(e)}")
            return []

    async def validate_learning(self, artifact: LearningArtifact) -> LearningArtifact:
        """
        The Validation Gatekeeper.
        Enforces the Golden Rule: No Evidence -> No Trusted Learning.
        """
        self.logger.info(f"Validating Artifact: {artifact.id}")
        
        # Security & Integrity Check: Ensure evidence exists
        if not artifact.evidence or len(artifact.evidence) == 0:
            self.logger.warning(f"Artifact {artifact.id} rejected: Missing verifiable evidence payload.")
            artifact.promote_state(LearningState.REJECTED, ConfidenceLevel.SPECULATIVE)
            return artifact
            
        # TODO (Future Evolution): Trigger A/B tests or Historical Replays here.
        # For now, if objective evidence exists from the tool outputs, we promote it.
        artifact.promote_state(LearningState.VALIDATED, ConfidenceLevel.SUPPORTED)
        self.logger.info(f"Artifact {artifact.id} passed the Validation Gate.")
        
        return artifact

    async def consolidate_knowledge(self, valid_artifacts: List[LearningArtifact]) -> None:
        """
        The Compound Layer.
        Persists validated artifacts to the configured repository and/or memory layer
        before promoting them to ACTIVE/TRUSTED. Fails closed when no persistence
        backend is available or when persistence raises.
        """
        for artifact in valid_artifacts:
            if artifact.state != LearningState.VALIDATED:
                continue

            previous_state = artifact.state
            previous_confidence = artifact.confidence
            persisted = False
            artifact_payload = redact_sensitive_data(artifact.model_dump(mode="json"))

            artifact.promote_state(LearningState.ACTIVE, ConfidenceLevel.TRUSTED)
            active_payload = redact_sensitive_data(artifact.model_dump(mode="json"))

            try:
                if self.memory_manager is not None:
                    if hasattr(self.memory_manager, "store_semantic_knowledge"):
                        result = self.memory_manager.store_semantic_knowledge(active_payload)
                        if inspect.isawaitable(result):
                            await result
                        persisted = True
                    elif (
                        hasattr(self.memory_manager, "episodic")
                        and self.memory_manager.episodic is not None
                        and hasattr(self.memory_manager.episodic, "store_event")
                    ):
                        evidence_agent = (
                            str(artifact.evidence.get("agent_id", "learning_runtime"))
                            if isinstance(artifact.evidence, dict)
                            else "learning_runtime"
                        )
                        record = EpisodicRecord(
                            agent_id=evidence_agent,
                            session_id=str(artifact.source_execution_trace),
                            event_type="learning.consolidated",
                            content=json.dumps(active_payload, ensure_ascii=False, default=str),
                            importance_score=1.0,
                            sensitivity="internal",
                            metadata={
                                "artifact_id": artifact.id,
                                "learning_type": artifact.type.value,
                                "source_trace_id": str(artifact.source_execution_trace),
                                "prior_state": previous_state.value,
                                "payload_digest_ready": bool(artifact_payload),
                            },
                        )
                        result = self.memory_manager.episodic.store_event(record)
                        if inspect.isawaitable(result):
                            await result
                        persisted = True

                if self.repository is not None and hasattr(self.repository, "save"):
                    save_result = self.repository.save(artifact)
                    if inspect.isawaitable(save_result):
                        await save_result
                    persisted = True

                if not persisted:
                    raise RuntimeError(
                        f"No persistence backend available to consolidate learning artifact {artifact.id}."
                    )

                self.logger.info(f"Consolidated Knowledge: {artifact.id} -> ACTIVE")
            except Exception as e:
                artifact.promote_state(previous_state, previous_confidence)
                self.logger.error(f"Failed to consolidate artifact {artifact.id} to Memory: {e}")
                raise

    def _build_extraction_prompt(self, reflection: StructuredReflection) -> str:
        """Formats the reflection payload for the LLM extraction request."""
        prompt = "--- REFLECTION DATA ---\n"
        prompt += f"Difference: {reflection.the_difference}\n"
        prompt += f"Why it happened: {reflection.why_it_happened}\n"
        prompt += f"Recommendation: {reflection.recommended_change}\n\n"
        prompt += "--- REQUIRED OUTPUT FORMAT ---\n"
        prompt += "Provide a JSON object with the following keys:\n"
        prompt += "- type (string): Choose exactly ONE from [RULE, PATTERN, ANTI_PATTERN, HEURISTIC, STRATEGY, FAILURE_MODE, SUCCESS_PATTERN]\n"
        prompt += "- inference (string): A concise, formal rule summarizing the lesson learned.\n"
        return prompt