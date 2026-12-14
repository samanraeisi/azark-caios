from abc import ABC, abstractmethod
from typing import Any, Dict, List, Optional
from nexus.domain.events import AzarkEvent
from core.learning.schemas import StructuredReflection, LearningArtifact

class ReflectionEngineProtocol(ABC):
    """
    Abstract Contract for the Reflection Engine.
    The Reflection Engine's sole responsibility is to analyze a completed execution,
    compare it against the intended goal, and structurally answer the 'Why' and 'What's Next'.
    """

    @abstractmethod
    async def reflect(
        self, 
        execution_event: AzarkEvent, 
        task_goal: str, 
        tool_results: List[Dict[str, Any]]
    ) -> StructuredReflection:
        """
        Analyzes the execution outcome.
        
        Args:
            execution_event: The final event emitted by the agent (success or failure).
            task_goal: What the agent was originally trying to achieve.
            tool_results: The objective evidence (logs, outputs, errors) from the execution phase.
            
        Returns:
            StructuredReflection: A deterministic, structured analysis of the execution.
        """
        pass


class LearningRuntimeProtocol(ABC):
    """
    Abstract Contract for the Learning Runtime.
    This component orchestrates the extraction, validation, and consolidation of Knowledge.
    It acts as the bridge between temporary 'Reflection' and permanent 'Engineering Capital'.
    """

    @abstractmethod
    async def extract_learnings(
        self, 
        reflection: StructuredReflection, 
        trace_id: str, 
        evidence_payload: Dict[str, Any]
    ) -> List[LearningArtifact]:
        """
        Parses a StructuredReflection to identify if any actual, reusable Knowledge was generated.
        If yes, it creates EXTRACTED LearningArtifacts.
        """
        pass

    @abstractmethod
    async def validate_learning(self, artifact: LearningArtifact) -> LearningArtifact:
        """
        Pushes a pending artifact through the Validation Gate.
        This could trigger automated tests, historical replay, or flag for Human Review.
        Mutates the artifact's State Machine (e.g., EXTRACTED -> VALIDATED).
        """
        pass

    @abstractmethod
    async def consolidate_knowledge(self, valid_artifacts: List[LearningArtifact]) -> None:
        """
        The final step in the Compound Loop.
        Takes VALIDATED artifacts and physically updates the OS architecture 
        (e.g., updating prompt templates, adjusting planner heuristics, or saving to Vector DB).
        """
        pass