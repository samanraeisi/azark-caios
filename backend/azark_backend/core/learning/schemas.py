import uuid
from datetime import datetime, timezone
from enum import Enum
from typing import Any

from pydantic import AliasChoices, BaseModel, Field


class LearningType(str, Enum):
    """Classifies learning artifacts for retrieval and behavior routing."""

    RULE = "RULE"
    PATTERN = "PATTERN"
    ANTI_PATTERN = "ANTI_PATTERN"
    HEURISTIC = "HEURISTIC"
    STRATEGY = "STRATEGY"
    CONSTRAINT = "CONSTRAINT"
    FAILURE_MODE = "FAILURE_MODE"
    SUCCESS_PATTERN = "SUCCESS_PATTERN"
    OPTIMIZATION = "OPTIMIZATION"
    KNOWLEDGE = "KNOWLEDGE"


class LearningConfidence(str, Enum):
    """Evidence-backed confidence assigned to a learning artifact."""

    SPECULATIVE = "SPECULATIVE"
    OBSERVED = "OBSERVED"
    SUPPORTED = "SUPPORTED"
    VALIDATED = "VALIDATED"
    TRUSTED = "TRUSTED"


ConfidenceLevel = LearningConfidence


class LearningState(str, Enum):
    """Lifecycle state of a learning artifact."""

    EXTRACTED = "EXTRACTED"
    PENDING_VALIDATION = "PENDING_VALIDATION"
    SUPPORTED = "SUPPORTED"
    VALIDATED = "VALIDATED"
    PROMOTED = "PROMOTED"
    ACTIVE = "ACTIVE"
    CONTRADICTED = "CONTRADICTED"
    DEPRECATED = "DEPRECATED"
    REJECTED = "REJECTED"


class StructuredReflection(BaseModel):
    """Structured summary of an execution and its outcome."""

    what_happened: str = Field(description="Objective summary of the execution result.")
    what_was_expected: str = Field(description="The intended outcome based on the Planner/RoutingDecision phase.")
    the_difference: str = Field(description="Delta between expected and actual outcome.")
    why_it_happened: str = Field(description="Hypothesized root cause of the difference.")
    what_worked: list[str] = Field(description="Actions or conditions that contributed to success.")
    what_failed: list[str] = Field(description="Actions or conditions that caused failure.")
    recommended_change: str | None = Field(description="Actionable advice for the next iteration.")


class LearningArtifact(BaseModel):
    """Versioned, evidence-backed learning shared by runtime and CI feedback."""

    id: str = Field(default_factory=lambda: f"LRN-{uuid.uuid4().hex[:8].upper()}")
    type: LearningType
    version: int = 1
    source_execution_trace: str = Field(
        validation_alias=AliasChoices("source_execution_trace", "source_execution_trace_id")
    )
    observation: str
    inference: str
    recommended_action: str
    context: dict[str, Any] | str
    evidence: dict[str, Any]
    confidence: LearningConfidence = LearningConfidence.OBSERVED
    validation_status: LearningState = Field(
        default=LearningState.EXTRACTED,
        validation_alias=AliasChoices("validation_status", "state"),
    )
    created_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))
    updated_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))
    supersedes_id: str | None = Field(
        default=None,
        validation_alias=AliasChoices("supersedes_id", "parent_id"),
    )
    version_reason: str | None = None
    review_history: list[dict[str, Any]] = Field(default_factory=list)

    @property
    def source_execution_trace_id(self) -> str:
        return self.source_execution_trace

    @property
    def state(self) -> LearningState:
        return self.validation_status

    @property
    def parent_id(self) -> str | None:
        return self.supersedes_id

    def promote_state(self, new_state: LearningState, new_confidence: LearningConfidence) -> None:
        self.validation_status = new_state
        self.confidence = new_confidence
        self.updated_at = datetime.now(timezone.utc)
