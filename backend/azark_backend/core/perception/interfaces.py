from abc import ABC, abstractmethod
from typing import Any, Dict
from core.world_model.state import WorldState

class BaseSensor(ABC):
    """
    Abstract Base Class for all Nexus Sensors (Vision, Audio, FileSystem, OS).
    Sensors do NOT think. They merely observe the environment and return structured data.
    """
    
    @abstractmethod
    def perceive(self) -> Dict[str, Any]:
        """
        Captures raw data from the environment and structures it.
        """
        pass

class PerceptionEngineProtocol(ABC):
    """
    The Orchestrator of Senses.
    Collects data from all registered sensors (Text, Voice, Vision, Logs) 
    and synthesizes it to update the global World Model.
    """
    
    @abstractmethod
    def register_sensor(self, sensor_name: str, sensor: BaseSensor) -> None:
        """Registers a new sense to the Nexus Engine."""
        pass
        
    @abstractmethod
    def observe_environment(self, current_world_model: WorldState) -> WorldState:
        """
        Polls all sensors, interprets the raw data, and returns an updated World Model 
        for the Cognitive Core to analyze.
        """
        pass