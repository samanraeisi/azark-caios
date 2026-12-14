import logging
from typing import Dict, Any
from core.tools.base import BaseTool, ToolContract, RiskLevel, ToolResult
from nexus.domain.providers import CodeIntelligenceProvider

logger = logging.getLogger("AZARK.Tools.CodeIntelligence")

class CodeIntelligenceTool(BaseTool):
    """
    Tool allowing agents to query codebase architecture and symbols.
    """
    def __init__(self, provider: CodeIntelligenceProvider):
        self.provider = provider
        self._my_contract = ToolContract(
            name="code_intelligence",
            description="Analyzes code structure, architecture, and locates symbols.",
            version="1.0",
            author="AZARK Nexus",
            risk_level=RiskLevel.LOW,
            input_schema={
                "type": "object",
                "properties": {
                    "action": {"type": "string", "enum": ["get_architecture", "find_symbol"]},
                    "target": {"type": "string", "description": "File path or symbol name"}
                },
                "required": ["action", "target"]
            },
            output_schema={"type": "object", "properties": {"result": {"type": "string"}}},
            required_capabilities=["code_analysis"]
        )
        super().__init__()

    @property
    def name(self) -> str: return self._my_contract.name
    @property
    def contract(self) -> ToolContract: return self._my_contract

    def _run(self, **kwargs) -> ToolResult:
        action = kwargs.get("action")
        target = kwargs.get("target")
        try:
            if action == "get_architecture":
                data = self.provider.get_architecture(target)
            elif action == "find_symbol":
                data = self.provider.find_symbol(target)
            else:
                return ToolResult(success=False, data={"result": "Invalid action."}, evidence={"error": action})
                
            return ToolResult(success=True, data={"result": data}, evidence={"action": action, "target": target})
        except Exception as e:
            logger.error(f"Code Intelligence action '{action}' failed: {str(e)}")
            return ToolResult(success=False, data={"result": f"Analysis failed: {str(e)}"}, evidence={"error": str(e)})
