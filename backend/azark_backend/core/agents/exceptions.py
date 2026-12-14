class AzarkAgentError(Exception):
    """Base exception class for all AZARK OS Agent SDK related errors."""
    pass


class AgentInitializationError(AzarkAgentError):
    """Raised when an agent fails to boot or attach to required subsystems."""
    pass


class AgentStateConflictError(AzarkAgentError):
    """Raised when an operation is attempted that conflicts with the current agent state."""
    pass


class AgentExecutionError(AzarkAgentError):
    """Raised when an agent encounters an unrecoverable error during task execution."""
    pass