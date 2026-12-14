class NexusDomainError(Exception):
    """Base exception for all Nexus Domain and Application errors."""
    pass


class StateTransitionError(NexusDomainError):
    """Raised when an invalid state transition or guard evaluation fails."""
    pass


class CognitiveCycleError(NexusDomainError):
    """Raised when an unrecoverable error occurs during the cognitive loop."""
    pass


class PlanningError(NexusDomainError):
    """Raised when the planner fails to generate or modify a Workflow."""
    pass


class ExecutionValidationError(NexusDomainError):
    """Raised when an Action fails pre-execution validation or authorization."""
    pass