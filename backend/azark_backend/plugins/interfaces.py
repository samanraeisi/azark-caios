from abc import ABC, abstractmethod
from typing import Any, Dict, List

class ITool(ABC):
    """
    Contract for an individual executable tool within AZARK OS.
    Tools must be atomic, stateless, and sandboxed where possible.
    """
    
    @property
    @abstractmethod
    def name(self) -> str:
        """Unique identifier for the tool (e.g., 'web_search', 'python_repl')."""
        pass

    @property
    @abstractmethod
    def description(self) -> str:
        """
        Clear description of what the tool does. 
        Crucial for the Core Brain to understand when to use it.
        """
        pass

    @abstractmethod
    def execute(self, **kwargs: Any) -> Dict[str, Any]:
        """
        Executes the tool's core logic with the provided arguments.
        Must handle its own internal errors and return a structured response.
        """
        pass

class IPlugin(ABC):
    """
    A Plugin is a collection of related tools (e.g., a 'NetworkPlugin' 
    might contain 'ping' and 'http_request' tools).
    """
    
    @property
    @abstractmethod
    def name(self) -> str:
        """Name of the plugin bundle."""
        pass

    @abstractmethod
    def get_tools(self) -> List[ITool]:
        """Returns all tools bundled within this plugin."""
        pass