import uuid
from datetime import datetime, timezone
from enum import Enum
from typing import Any, Dict, List, Optional
from pydantic import BaseModel, Field


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


class TaskState(str, Enum):
    PENDING = "PENDING"
    PLANNING = "PLANNING"
    ROUTING = "ROUTING"
    ASSIGNED = "ASSIGNED"
    RUNNING = "RUNNING"
    OBSERVING = "OBSERVING"
    EVALUATING = "EVALUATING"
    COMPLETED = "COMPLETED"
    FAILED = "FAILED"
    RETRYING = "RETRYING"
    CANCELLED = "CANCELLED"
    BLOCKED = "BLOCKED"
    INTERRUPTED = "INTERRUPTED"


TERMINAL_WORKFLOW_TASK_STATES = frozenset(
    {
        TaskState.COMPLETED,
        TaskState.FAILED,
        TaskState.CANCELLED,
        TaskState.BLOCKED,
    }
)


class Task(BaseModel):
    id: uuid.UUID = Field(default_factory=uuid.uuid4)
    workflow_id: uuid.UUID = Field(default_factory=uuid.uuid4)
    parent_task_id: Optional[uuid.UUID] = None
    graph_id: Optional[uuid.UUID] = None  # Legacy support for MVP
    title: str = "Untitled"
    description: str = ""
    state: TaskState = Field(default=TaskState.PENDING)
    status: str = "PENDING"  # Legacy support
    task_type: str = "generic"
    intent: str = ""
    domain: str = "general"
    required_capabilities: List[str] = Field(default_factory=list)
    allowed_tools: List[str] = Field(default_factory=list)
    dependencies: List[uuid.UUID] = Field(default_factory=list)
    assigned_agent: Optional[str] = None
    selected_model: Optional[str] = None
    input_data: Dict[str, Any] = Field(default_factory=dict)
    output_data: Dict[str, Any] = Field(default_factory=dict)
    retry_count: int = 0
    max_retries: int = 1
    deadline_seconds: Optional[float] = None
    deadline_at: Optional[datetime] = None
    idempotency_key: Optional[str] = None
    completion_criteria: List[str] = Field(default_factory=list)
    checkpoint: Dict[str, Any] = Field(default_factory=dict)
    error_message: Optional[str] = None
    created_at: datetime = Field(default_factory=utc_now)
    updated_at: datetime = Field(default_factory=utc_now)


class WorkflowState(str, Enum):
    PENDING = "PENDING"
    RUNNING = "RUNNING"
    COMPLETED = "COMPLETED"
    FAILED = "FAILED"
    CANCELLED = "CANCELLED"


class Workflow(BaseModel):
    id: uuid.UUID = Field(default_factory=uuid.uuid4)
    goal_id: uuid.UUID = Field(default_factory=uuid.uuid4)
    parent_workflow_id: Optional[uuid.UUID] = None
    state: WorkflowState = Field(default=WorkflowState.PENDING)
    tasks: List[Task] = Field(default_factory=list)
    nodes: List[Task] = Field(default_factory=list)  # Legacy support
    version: int = 1
    idempotency_key: Optional[str] = None
    checkpoint: Dict[str, Any] = Field(default_factory=dict)
    aggregated_evidence: List[Dict[str, Any]] = Field(default_factory=list)
    completion_verified: bool = False
    created_at: datetime = Field(default_factory=utc_now)
