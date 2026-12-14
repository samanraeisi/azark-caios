import logging
from typing import Dict, Any, List, Optional
from plugins.base import BasePlugin

logger = logging.getLogger("AZARK.Plugins.Manager")

class PluginManager:
    """
    Central registry and lifecycle manager for all AZARK OS Plugins.
    Connects the active AI Engine to the physical tools.
    """
    
    def __init__(self):
        # Dictionary to store active plugins by name
        self._plugins: Dict[str, BasePlugin] = {}
        self.event_bus = None

    def initialize(self, event_bus) -> None:
        """Kernel lifecycle hook."""
        self.event_bus = event_bus
        # Initialize all currently registered plugins
        for plugin_name, plugin in self._plugins.items():
            plugin.initialize(event_bus)
        logger.info("PluginManager initialized and connected to Event Bus.")

    def shutdown(self) -> None:
        """Kernel lifecycle hook."""
        logger.info("PluginManager shutting down.")
        
    def register_plugin(self, plugin: BasePlugin) -> None:
        """
        Registers a new plugin to the system.
        """
        if plugin.name in self._plugins:
            logger.warning(f"Plugin '{plugin.name}' is already registered. Skipping.")
            return
            
        self._plugins[plugin.name] = plugin
        
        # If the manager is already initialized, initialize the new plugin immediately
        if self.event_bus:
            plugin.initialize(self.event_bus)
            
        logger.info(f"Successfully registered plugin: {plugin.name}")

    def get_all_plugins(self) -> List[BasePlugin]:
        """
        Returns a list of all active plugins. 
        Used by the AzarkBrain to extract tool schemas.
        """
        return list(self._plugins.values())
        
    def get_plugin(self, plugin_name: str) -> Optional[BasePlugin]:
        """Retrieves a specific plugin by name."""
        return self._plugins.get(plugin_name)