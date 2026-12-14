from abc import ABC, abstractmethod
from typing import Any, Dict
from nexus.domain.events import EventBus

class IComponent(ABC):
    """
    Base interface for all major AZARK OS components (Brain, Memory, Agents).
    Ensures a standardized lifecycle management across the OS.
    """
    
    @abstractmethod
    def initialize(self, event_bus: EventBus) -> None:
        """
        Initializes the component and links it to the central EventBus.
        """
        pass

    @abstractmethod
    def shutdown(self) -> None:
        """Safely shuts down the component and releases resources."""
        pass

class IKernel(ABC):
    """
    Interface for the Core Kernel of AZARK OS.
    Acts as the central registry and orchestrator for all components.
    """
    
    @abstractmethod
    def register_component(self, name: str, component: IComponent) -> None:
        """Registers a new modular component into the Kernel."""
        pass

    @abstractmethod
    def boot(self) -> None:
        """Bootstraps the OS and starts all registered components."""
        pass
