import logging
from typing import Dict, Any
from core.tools.base import BaseTool, ToolContract, RiskLevel, ToolResult
from nexus.domain.providers import BrowserProvider

logger = logging.getLogger("AZARK.Tools.Browser")

class BrowserTool(BaseTool):
    """
    Tool allowing agents to interact with web pages and extract data.
    """
    def __init__(self, provider: BrowserProvider):
        self.provider = provider
        self._my_contract = ToolContract(
            name="browser_automation",
            description="Navigates URLs, extracts DOM data, and interacts with web pages.",
            version="1.0",
            author="AZARK Nexus",
            risk_level=RiskLevel.HIGH, # High risk due to external network access
            input_schema={
                "type": "object",
                "properties": {
                    "action": {"type": "string", "enum": ["navigate", "extract", "click", "close"]},
                    "target": {"type": "string", "description": "URL or DOM selector"}
                },
                "required": ["action"]
            },
            output_schema={"type": "object", "properties": {"result": {"type": "string"}}},
            required_capabilities=["web_ops"]
        )
        super().__init__()

    @property
    def name(self) -> str: return self._my_contract.name
    @property
    def contract(self) -> ToolContract: return self._my_contract

    def _run(self, **kwargs) -> ToolResult:
        action = kwargs.get("action")
        target = kwargs.get("target", "")
        
        try:
            if action == "navigate":
                success = self.provider.navigate(target)
                return ToolResult(success=success, data={"result": f"Navigated to {target}"}, evidence={"url": target})
            
            elif action == "extract":
                data = self.provider.extract(target)
                return ToolResult(success=True, data={"result": data}, evidence={"selector": target})
                
            elif action == "click":
                success = self.provider.click(target)
                return ToolResult(success=success, data={"result": f"Clicked {target}"}, evidence={"selector": target})
                
            elif action == "close":
                self.provider.close()
                return ToolResult(success=True, data={"result": "Browser closed"}, evidence={})
                
            else:
                return ToolResult(success=False, data={"result": "Invalid action."}, evidence={"error": action})
                
        except Exception as e:
            logger.error(f"Browser action '{action}' failed: {str(e)}")
            return ToolResult(success=False, data={"result": f"Browser error: {str(e)}"}, evidence={"error": str(e)})
