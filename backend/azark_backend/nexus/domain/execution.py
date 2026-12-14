import uuid
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional
from pydantic import BaseModel, Field

def utc_now() -> datetime:
    return datetime.now(timezone.utc)

class TaskAction(BaseModel):
    id: uuid.UUID = Field(default_factory=uuid.uuid4)
    task_id: uuid.UUID = Field(default_factory=uuid.uuid4)
    tool_name: str
    operation: str
    arguments: Dict[str, Any] = Field(default_factory=dict)
    risk_level: str = "LOW"
    requires_approval: bool = False
    compensating_action: Optional[str] = None

class TaskObservation(BaseModel):
    id: uuid.UUID = Field(default_factory=uuid.uuid4)
    action_id: uuid.UUID
    status: str
    result: Any = None
    facts: Dict[str, Any] = Field(default_factory=dict)
    metrics: Dict[str, float] = Field(default_factory=dict)
    timestamp: datetime = Field(default_factory=utc_now)

class TaskResult(BaseModel):
    success: bool
    output: Any = None
    error: Optional[str] = None
    duration_ms: Optional[int] = None
    metadata: Dict[str, Any] = Field(default_factory=dict)

class TaskAttempt(BaseModel):
    id: uuid.UUID = Field(default_factory=uuid.uuid4)
    task_id: uuid.UUID
    agent_id: str = "system"
    strategy: str = "default"
    actions: List[TaskAction] = Field(default_factory=list)
    observations: List[TaskObservation] = Field(default_factory=list)
    result: Optional[TaskResult] = None
    started_at: datetime = Field(default_factory=utc_now)
    completed_at: Optional[datetime] = None

class RoutingDecision(BaseModel):
    task_id: uuid.UUID
    agent: Optional[str] = None
    model: Optional[str] = None
    tools: List[str] = Field(default_factory=list)
    strategy: str = "default"
    confidence: float = 1.0
    reason: Optional[str] = None
    metadata: Dict[str, Any] = Field(default_factory=dict)

class Evaluation(BaseModel):
    task_id: uuid.UUID
    verdict: str
    score: float
    reasons: List[str] = Field(default_factory=list)
    criteria_results: Dict[str, bool] = Field(default_factory=dict)
    next_action: Optional[str] = None
