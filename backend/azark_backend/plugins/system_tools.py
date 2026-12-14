import logging
from typing import Dict, Any, List
from plugins.base import BasePlugin

logger = logging.getLogger("AZARK.Plugins.System")

class SystemEssentialsPlugin(BasePlugin):
    """
    Core system tools for AZARK OS. Provides foundational arithmetic and file stubs.
    """
    
    def __init__(self):
        self.name = "SystemEssentials"  
        self.event_bus = None

    def initialize(self, event_bus) -> None:
        self.event_bus = event_bus
        logger.info("SystemEssentialsPlugin successfully attached to Kernel.")

    def get_tool_schemas(self) -> List[Dict[str, Any]]:
        return [
            {
                "name": "calculate_metrics",
                "description": "Performs basic math operations. Useful for code metrics or numerical verification.",
                "parameters": {
                    "type": "object",
                    "properties": {
                        "a": {"type": "number", "description": "First number"},
                        "b": {"type": "number", "description": "Second number"},
                        "operation": {"type": "string", "enum": ["add", "multiply"]}
                    },
                    "required": ["a", "b", "operation"]
                }
            }
        ]

    async def execute_tool(self, tool_name: str, arguments: Dict[str, Any]) -> Any:
        if tool_name == "calculate_metrics":
            a = arguments.get("a")
            b = arguments.get("b")
            op = arguments.get("operation")
            
            if op == "add":
                return {"result": a + b}
            elif op == "multiply":
                return {"result": a * b}
                
        raise ValueError(f"Unknown tool '{tool_name}' in SystemEssentialsPlugin.")