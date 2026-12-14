from dataclasses import dataclass, field
from datetime import datetime
from uuid import UUID
from typing import Any, Optional


@dataclass
class Goal:
    """The overarching objective requested by the user or system."""
    id: UUID
    user_id: UUID
    description: str
    status: str
    priority: int = 0
    metadata: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class Intent:
    """Parsed intention extracted from user input."""
    name: str
    confidence: float
    entities: dict[str, Any]
    raw_input: str


@dataclass
class Context:
    """The assembled runtime context required for planning and execution."""
    user_id: UUID
    goal: Goal
    conversation: list[dict[str, Any]] = field(default_factory=list)
    memories: list[Any] = field(default_factory=list)
    project_data: dict[str, Any] = field(default_factory=dict)
    runtime_data: dict[str, Any] = field(default_factory=dict)
    metadata: dict[str, Any] = field(default_factory=dict)


@dataclass
class CognitiveCycle:
    """Tracks the lifecycle and state of a cognitive processing loop."""
    id: UUID
    user_id: UUID
    goal_id: UUID
    state: str
    created_at: datetime
    context_id: Optional[UUID] = None
    plan_id: Optional[UUID] = None
    current_task_id: Optional[UUID] = None
    iteration: int = 0
    max_iterations: int = 5
    metadata: dict[str, Any] = field(default_factory=dict)