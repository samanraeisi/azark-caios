from abc import ABC, abstractmethod
from typing import Dict, Any, List

class BasePlugin(ABC):
    """
    Abstract Base Class for all AZARK OS Plugins.
    Defines the contract for tool discovery and execution.
    """
    
    @abstractmethod
    def initialize(self, event_bus) -> None:
        """Initializes the plugin and binds it to the system environment."""
        pass

    @abstractmethod
    def get_tool_schemas(self) -> List[Dict[str, Any]]:
        """
        Returns the list of tools provided by this plugin in JSON Schema format.
        """
        pass

    @abstractmethod
    async def execute_tool(self, tool_name: str, arguments: Dict[str, Any]) -> Any:
        """
        Executes a specific tool provided by this plugin.
        """
        pass