from abc import ABC, abstractmethod
from typing import Any, Dict

class IAgent(ABC):
    """
    Core contract for all AZARK OS Agents.
    Defines the mandatory methods for task processing and observation.
    """
    
    @abstractmethod
    def process_task(self, task_payload: Dict[str, Any]) -> Dict[str, Any]:
        """
        Synchronous or asynchronous execution of a specific task.
        Takes a payload and returns the execution result.
        """
        pass

    @abstractmethod
    def think(self, context: str) -> None:
        """
        Represents the internal reasoning step of the agent before acting.
        Useful for Chain-of-Thought implementations in the future.
        """
        pass