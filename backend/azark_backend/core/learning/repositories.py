import logging
import uuid
from typing import Dict, List, Optional
from core.learning.schemas import LearningArtifact, LearningState, LearningType

logger = logging.getLogger("LearningRepository")

class InMemoryLearningRepository:
    """
    Stores and manages the lifecycle and versioning of Learning Artifacts.
    Implements Phase 11 Versioning logic to evolve rules based on new evidence.
    """
    def __init__(self):
        self._storage: Dict[str, LearningArtifact] = {}

    def save(self, artifact: LearningArtifact) -> None:
        """Saves or updates a learning artifact."""
        self._storage[artifact.id] = artifact
        logger.debug(f"Saved Learning Artifact [{artifact.id}] v{artifact.version} - State: {artifact.validation_status.value}")

    def get(self, artifact_id: str) -> Optional[LearningArtifact]:
        """Retrieves a specific learning artifact by ID."""
        return self._storage.get(artifact_id)

    def get_all_active(self) -> List[LearningArtifact]:
        """Fetches all currently ACTIVE knowledge for injection into the Compound Engine."""
        return [a for a in self._storage.values() if a.validation_status == LearningState.ACTIVE]

    async def get_active_knowledge(
        self, learning_type: Optional[LearningType] = None
    ) -> List[LearningArtifact]:
        """Async contract matching PersistentLearningRepository and CompoundEngine."""
        return [
            a
            for a in self._storage.values()
            if a.validation_status == LearningState.ACTIVE
            and (learning_type is None or a.type == learning_type)
        ]
        
    def get_by_type(self, artifact_type: str) -> List[LearningArtifact]:
        """Fetches artifacts by their classification type."""
        return [a for a in self._storage.values() if a.type.value == artifact_type]

    def evolve_artifact(
        self, 
        old_artifact_id: str, 
        new_evidence: dict, 
        new_inference: str, 
        reason: str, 
        new_confidence=None
    ) -> LearningArtifact:
        """
        PHASE 11: Evolves an existing artifact into a new version.
        Archives the old version (DEPRECATED) and creates a new pending version.
        """
        old_artifact = self.get(old_artifact_id)
        if not old_artifact:
            raise ValueError(f"Artifact {old_artifact_id} not found.")

        # 1. Deprecate the old version
        old_artifact.validation_status = LearningState.DEPRECATED
        self.save(old_artifact)

        # 2. Extract base ID without version suffix for clean numbering
        base_id = old_artifact.id.split('_v')[0]
        new_version_num = old_artifact.version + 1
        new_artifact_id = f"{base_id}_v{new_version_num}"

        # 3. Create the new version linking back to the parent
        new_artifact = LearningArtifact(
            id=new_artifact_id,
            type=old_artifact.type,
            source_execution_trace=new_evidence.get("trace_id", old_artifact.source_execution_trace),
            evidence=new_evidence,
            confidence=new_confidence or old_artifact.confidence,
            context=old_artifact.context,
            observation=old_artifact.observation,
            inference=new_inference,
            recommended_action=old_artifact.recommended_action,
            validation_status=LearningState.PENDING_VALIDATION, # Requires re-validation
            version=new_version_num,
            parent_id=old_artifact.id,
            version_reason=reason
        )
        
        self.save(new_artifact)
        
        logger.info(
            f"Knowledge Evolved: {old_artifact.id} (DEPRECATED) -> {new_artifact.id} (PENDING_VALIDATION). "
            f"Reason: {reason}"
        )
        return new_artifact
# Backward compatibility alias
LearningRepositoryProtocol = InMemoryLearningRepository
