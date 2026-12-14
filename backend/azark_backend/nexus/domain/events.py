import uuid
from datetime import datetime, timezone
from enum import Enum, IntEnum
from typing import Any, Dict, Protocol, Callable, Union

from pydantic import BaseModel, Field, ConfigDict

class EventPriority(IntEnum):
    CRITICAL = 1
    HIGH = 2
    NORMAL = 3
    LOW = 4

class SystemEventType(str, Enum):
    """Standardized Event Types for AZARK OS to ensure decoupled communication."""
    # Task Lifecycle
    TASK_CREATED = "task.created"
    TASK_PLANNED = "task.planned"
    TASK_ROUTED = "task.routed"
    TASK_ASSIGNED = "task.assigned"
    TASK_STARTED = "task.started"
    TASK_RETRYING = "task.retrying"
    TASK_COMPLETED = "task.completed"
    TASK_FAILED = "task.failed"
    TASK_CANCELLED = "task.cancelled"
    
    # Action & Observation
    ACTION_STARTED = "action.started"
    ACTION_EXECUTED = "action.executed"
    VERIFICATION_COMPLETED = "verification.completed"
    OBSERVATION_RECEIVED = "observation.received"
    
    # Agent Lifecycle
    AGENT_REGISTERED = "agent.registered"
    AGENT_UNAVAILABLE = "agent.unavailable"
    
    # Workflow Lifecycle
    WORKFLOW_STARTED = "workflow.started"
    WORKFLOW_COMPLETED = "workflow.completed"


def utc_now() -> datetime:
    return datetime.now(timezone.utc)

class AzarkEvent(BaseModel):
    id: uuid.UUID = Field(default_factory=uuid.uuid4)
    # Type accepts the strict Enum but falls back to str for custom events
    type: Union[SystemEventType, str] = Field(...)
    source: str = Field(...)
    time: datetime = Field(default_factory=utc_now)
    priority: EventPriority = Field(default=EventPriority.NORMAL)
    trace_id: uuid.UUID = Field(default_factory=uuid.uuid4)
    data: Dict[str, Any] = Field(default_factory=dict)

    # use_enum_values ensures Redis receives primitive strings instead of Enum objects
    model_config = ConfigDict(populate_by_name=True, use_enum_values=True)

# Alias for backward compatibility if needed in Nexus
DomainEvent = AzarkEvent

class EventBus(Protocol):
    async def publish(self, event: AzarkEvent) -> None:
        ...

    def subscribe(self, event_type: str, handler: Callable) -> None:
        ...
