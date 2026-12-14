from abc import ABC, abstractmethod
from typing import Any, Dict, List, Optional

class IMemoryStore(ABC):
    """
    Base contract for individual memory storage systems.
    Can be implemented for RAM (Short-term), Vector DBs (Long-term), or Files (Project).
    """
    
    @abstractmethod
    def store(self, key: str, value: Any, metadata: Optional[Dict[str, Any]] = None) -> None:
        """Stores a payload with optional contextual metadata."""
        pass

    @abstractmethod
    def retrieve(self, query: str, limit: int = 5) -> List[Any]:
        """Retrieves data based on the specific logic of the store (e.g., Semantic or Exact)."""
        pass

class IMemoryManager(ABC):
    """
    The main facade for the Memory System.
    Agents will interact with this interface rather than underlying databases.
    """
    
    @abstractmethod
    def remember_short_term(self, key: str, value: Any) -> None:
        """Saves highly volatile, session-specific data."""
        pass

    @abstractmethod
    def remember_long_term(self, key: str, value: Any, metadata: Dict[str, Any]) -> None:
        """Saves persistent data for future semantic retrieval."""
        pass

    @abstractmethod
    def recall(self, query: str, strategy: str = "semantic") -> List[Any]:
        """Recalls memory across tiers based on the provided strategy."""
        pass