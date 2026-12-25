import logging
import json
from typing import List, Optional, Tuple

from core.learning.schemas import LearningArtifact, LearningState, LearningConfidence
from core.learning.repositories import InMemoryLearningRepository
from core.llm.base import BaseLLMProvider

logger = logging.getLogger("ContradictionEngine")

class ContradictionEngine:
    """
    The Nexus Contradiction Resolution Engine (PHASE 12).
    Evaluates new learning artifacts against the existing ACTIVE knowledge base.
    If a logical contradiction is detected, it compares evidence/confidence and 
    resolves the conflict by deprecating or rejecting the weaker artifact.
    """

    def __init__(self, repository: InMemoryLearningRepository, llm_provider: BaseLLMProvider):
        self.repository = repository
        self.llm_provider = llm_provider

    async def detect_and_resolve(self, new_artifact: LearningArtifact) -> LearningArtifact:
        """
        The main entrypoint for the resolution pipeline.
        Returns the resolved artifact (which could be the new one, or the new one marked as REJECTED).
        """
        active_artifacts = self.repository.get_all_active()
        if not active_artifacts:
            # No existing knowledge to contradict
            return new_artifact

        logger.info(f"Checking artifact [{new_artifact.id}] for contradictions against {len(active_artifacts)} active rules.")

        # 1. Detect Contradiction via LLM
        contradicted_id, reason = await self._check_for_contradiction(new_artifact, active_artifacts)

        if not contradicted_id:
            logger.info(f"No contradictions found for [{new_artifact.id}].")
            return new_artifact

        # 2. Resolve the Conflict
        existing_artifact = self.repository.get(contradicted_id)
        if existing_artifact:
            logger.warning(f"Contradiction detected! [{new_artifact.id}] vs [{existing_artifact.id}]. Reason: {reason}")
            new_artifact = self._resolve_conflict(new_artifact, existing_artifact, reason)
            
        return new_artifact

    async def _check_for_contradiction(
        self, 
        new_artifact: LearningArtifact, 
        active_artifacts: List[LearningArtifact]
    ) -> Tuple[Optional[str], Optional[str]]:
        """
        Uses the LLM to logically compare the new inference against active knowledge.
        Returns (Contradicted_Artifact_ID, Reason) if a conflict exists.
        """
        # Build a strict payload for the LLM
        existing_knowledge_json = [
            {"id": a.id, "inference": a.inference, "context": a.context} 
            for a in active_artifacts
        ]
        
        system_prompt = (
            "You are the Logical Resolution Engine of Azark OS. Your job is strictly to detect logical contradictions "
            "between a NEW rule and a list of EXISTING rules. A contradiction occurs if applying both rules simultaneously "
            "to the same situation is impossible or leads to opposite actions. "
            "Output strictly in JSON format matching the requested schema."
        )

        context_prompt = (
            f"--- NEW RULE ---\n"
            f"Inference: {new_artifact.inference}\n"
            f"Context: {new_artifact.context}\n\n"
            f"--- EXISTING ACTIVE RULES ---\n"
            f"{json.dumps(existing_knowledge_json, indent=2)}\n\n"
            "--- OUTPUT SCHEMA ---\n"
            "{\n"
            '  "has_contradiction": boolean,\n'
            '  "contradicted_artifact_id": "string (null if no contradiction)",\n'
            '  "reason": "string (brief explanation)"\n'
            "}"
        )

        try:
            raw_response = await self.llm_provider.generate_response(system_prompt, context_prompt)
            parsed_data = json.loads(raw_response) if isinstance(raw_response, str) else raw_response
            
            if parsed_data.get("has_contradiction"):
                return parsed_data.get("contradicted_artifact_id"), parsed_data.get("reason")
            return None, None

        except Exception as e:
            logger.error(f"Failed to parse contradiction LLM response: {str(e)}")
            return None, None

    def _resolve_conflict(
        self, 
        new_artifact: LearningArtifact, 
        existing_artifact: LearningArtifact,
        reason: str
    ) -> LearningArtifact:
        """
        Determines the winner based on Confidence levels and Recency.
        (In a fully mature system, this would also query the MetricsEngine for historical scores).
        """
        confidence_hierarchy = {
            LearningConfidence.SPECULATIVE: 1,
            LearningConfidence.OBSERVED: 2,
            LearningConfidence.SUPPORTED: 3,
            LearningConfidence.VALIDATED: 4,
            LearningConfidence.TRUSTED: 5
        }

        new_weight = confidence_hierarchy.get(new_artifact.confidence, 0)
        old_weight = confidence_hierarchy.get(existing_artifact.confidence, 0)

        if new_weight > old_weight:
            # New evidence is stronger. Evolve the old rule and deprecate it.
            logger.info(f"[{new_artifact.id}] overrides [{existing_artifact.id}] due to higher confidence.")
            
            # Use Phase 11 Versioning logic to gracefully archive the old knowledge
            self.repository.evolve_artifact(
                old_artifact_id=existing_artifact.id,
                new_evidence=new_artifact.evidence,
                new_inference=new_artifact.inference,
                reason=f"Overridden by stronger evidence. {reason}",
                new_confidence=new_artifact.confidence
            )
            # We don't return the raw new_artifact anymore, since evolve_artifact created a versioned one.
            # However, for the pipeline to continue, we can just mark this raw one as CONTRADICTED 
            # (since it was merged into the evolution) or let it pass if we want it separate.
            # Cleanest approach: mark the new raw artifact as PROMOTED (or just let it pass) 
            # while the old is deprecated.
            existing_artifact.validation_status = LearningState.DEPRECATED
            self.repository.save(existing_artifact)
            return new_artifact

        elif old_weight > new_weight:
            # Old rule is proven and trusted. The new observation is likely a statistical anomaly or hallucination.
            logger.warning(f"[{new_artifact.id}] rejected. Existing knowledge [{existing_artifact.id}] is more trusted.")
            new_artifact.validation_status = LearningState.CONTRADICTED
            return new_artifact

        else:
            # Tie-breaker: If both have the same confidence, newer knowledge (with fresh evidence) wins, 
            # but requires validation.
            logger.info(f"Confidence tie. Newer observation [{new_artifact.id}] tentatively replaces [{existing_artifact.id}].")
            existing_artifact.validation_status = LearningState.DEPRECATED
            self.repository.save(existing_artifact)
            
            # Since it's a tie, we drop the confidence of the new rule to PENDING_VALIDATION to be safe.
            new_artifact.validation_status = LearningState.PENDING_VALIDATION
            return new_artifact