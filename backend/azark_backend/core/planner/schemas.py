"""
Core data contracts and schemas for AZARK Planner-Critic Engine.
Defines typed plan versions, steps, rollbacks, verification steps, and critique findings.
"""

from __future__ import annotations

import enum
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional
from pydantic import BaseModel, Field


class RiskSeverity(str, enum.Enum):
    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"
    CRITICAL = "critical"


class CritiqueFamily(str, enum.Enum):
    FEASIBILITY = "feasibility"
    RISK = "risk"
    MISSING_STEPS = "missing_steps"
    UNSAFE_SEQUENCING = "unsafe_sequencing"
    UNVERIFIED_DEPENDENCIES = "unverified_dependencies"
    WEAK_ROLLBACK = "weak_rollback"
    SANDBOX_VIOLATION = "sandbox_violation"


class PlanStatus(str, enum.Enum):
    DRAFT = "draft"
    GATES_FAILED = "gates_failed"
    CRITIQUE_REJECTED = "critique_rejected"
    APPROVED = "approved"
    ESCALATED = "escalated"
    ABORTED = "aborted"


class RollbackStep(BaseModel):
    """Declarative rollback contract for reverting a task step."""
    step_id: str
    action: str
    target_path: Optional[str] = None
    restores_state: str = Field(description="Description of the state restored")
    restoration_evidence: str = Field(description="Command or check proving rollback succeeded")


class VerificationStep(BaseModel):
    """Validation step asserting that a task succeeded before proceeding."""
    step_id: str
    target_step_id: str
    assertion_type: str = Field(description="e.g. exit_code, file_exists, pattern_match")
    expected_value: Any
    fail_closed: bool = True


class PlanStep(BaseModel):
    """Individual atomic execution step within a plan."""
    id: str
    name: str
    action: str
    parameters: Dict[str, Any] = Field(default_factory=dict)
    target_path: Optional[str] = None
    dependencies: List[str] = Field(default_factory=list, description="IDs of steps that must complete first")
    preconditions: List[str] = Field(default_factory=list, description="State conditions required prior to execution")
    verification: Optional[VerificationStep] = None
    rollback: Optional[RollbackStep] = None
    is_high_risk: bool = False


class Finding(BaseModel):
    """Severity-graded finding emitted by deterministic gates or LLM critic."""
    id: str
    family: CritiqueFamily
    severity: RiskSeverity
    message: str
    target_step_id: Optional[str] = None
    suggested_fix: Optional[str] = None


class PlanVersion(BaseModel):
    """Immutable versioned plan artifact."""
    plan_id: str
    version: int = 1
    goal: str
    steps: List[PlanStep] = Field(default_factory=list)
    created_at: str = Field(default_factory=lambda: datetime.now(timezone.utc).isoformat())


class CritiqueReport(BaseModel):
    """Consolidated critique evaluation containing gate or critic findings."""
    plan_id: str
    version: int
    approved: bool
    status: PlanStatus
    reason_code: str
    findings: List[Finding] = Field(default_factory=list)
    requires_escalation: bool = False
    timestamp: str = Field(default_factory=lambda: datetime.now(timezone.utc).isoformat())
