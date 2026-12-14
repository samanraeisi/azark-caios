from dataclasses import dataclass
from typing import Protocol, Optional


@dataclass(frozen=True)
class Transition:
    """Represents a state transition rule within the Nexus state machine."""
    source: str
    event: str
    target: str
    guard: Optional[str] = None


class StateMachine(Protocol):
    """Protocol defining the core operations of the Nexus State Machine."""
    
    def current_state(self) -> str:
        ...

    def can_transition(self, event: str) -> bool:
        ...

    def transition(self, event: str) -> str:
        ...


class CognitiveState:
    """Constants defining the standard cognitive lifecycle states."""
    IDLE = "idle"
    UNDERSTANDING = "understanding"
    CONTEXT_BUILDING = "context_building"
    PLANNING = "planning"
    DECIDING = "deciding"
    EXECUTING = "executing"
    OBSERVING = "observing"
    EVALUATING = "evaluating"
    REPLANNING = "replanning"
    BLOCKED = "blocked"
    COMPLETED = "completed"
    FAILED = "failed"
    CANCELLED = "cancelled"