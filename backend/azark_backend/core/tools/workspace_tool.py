import logging
from typing import Dict, Any
from core.tools.base import BaseTool, ToolContract, RiskLevel, ToolResult
from nexus.domain.providers import WorkspaceProvider

logger = logging.getLogger("AZARK.Tools.Workspace")

class WorkspaceTool(BaseTool):
    """
    Tool exposing workspace capabilities (read/write/exec) to agents via the WorkspaceProvider contract.
    """
    def __init__(self, provider: WorkspaceProvider):
        self.provider = provider
        self._my_contract = ToolContract(
            name="workspace_tool",
            description="Allows agents to read, write files, and execute shell commands in a safe workspace.",
            version="1.0",
            author="AZARK Nexus",
            risk_level=RiskLevel.HIGH,
            input_schema={
                "type": "object",
                "properties": {
                    "action": {"type": "string", "enum": ["read", "write", "exec", "list"]},
                    "path": {"type": "string"},
                    "content": {"type": "string"},
                    "command": {"type": "string"}
                },
                "required": ["action"]
            },
            output_schema={"type": "object", "properties": {"result": {"type": "string"}}},
            required_capabilities=["basic_execution", "workspace_access"]
        )
        super().__init__()

    @property
    def name(self) -> str:
        return self._my_contract.name

    @property
    def contract(self) -> ToolContract:
        return self._my_contract

    def _run(self, **kwargs) -> ToolResult:
        action = kwargs.get("action")
        try:
            if action == "read":
                data = self.provider.read_file(kwargs.get("path", ""))
                return ToolResult(success=True, data={"result": data}, evidence={"action": "read", "path": kwargs.get("path")})
            
            elif action == "write":
                self.provider.write_file(kwargs.get("path", ""), kwargs.get("content", ""))
                return ToolResult(success=True, data={"result": "File written successfully."}, evidence={"action": "write", "path": kwargs.get("path")})
            
            elif action == "exec":
                data = self.provider.exec(kwargs.get("command", ""))
                return ToolResult(success=True, data={"result": data}, evidence={"action": "exec", "command": kwargs.get("command")})
            
            elif action == "list":
                data = self.provider.list_files(kwargs.get("path", ""))
                return ToolResult(success=True, data={"result": "\n".join(data)}, evidence={"action": "list", "path": kwargs.get("path")})
            
            else:
                return ToolResult(success=False, data={"result": "Invalid action."}, evidence={"error": action})
                
        except Exception as e:
            logger.error(f"Workspace action '{action}' failed: {str(e)}")
            return ToolResult(success=False, data={"result": f"Execution failed: {str(e)}"}, evidence={"error": str(e)})
