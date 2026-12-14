"""
Single-purpose Terminal Exec Tool for AZARK OS.
Executes allowlisted binaries without shell execution (SEC-02).
"""

from pathlib import Path
from typing import Any
from core.tools.base import BaseTool
from core.tools.schemas import ToolContract, ToolResult, RiskLevel
from plugins.file_system import FileSystemPlugin


class TerminalExecTool(BaseTool):
    """Tool for running strictly allowlisted binaries without shell interpreters."""

    def __init__(self, workspace_root: Path = Path("./azark_workspace")):
        self.workspace_root = workspace_root.resolve()
        self.fs_plugin = FileSystemPlugin(workspace_dir=str(self.workspace_root))
        super().__init__()

    @property
    def name(self) -> str:
        return "terminal_exec"

    @property
    def contract(self) -> ToolContract:
        return ToolContract(
            name=self.name,
            description="Executes strictly allowlisted commands (pytest, git, python) without shell chaining.",
            input_schema={
                "type": "object",
                "properties": {
                    "command": {"type": "string", "description": "Allowlisted command to run"}
                },
                "required": ["command"],
            },
            output_schema={
                "type": "object",
                "properties": {
                    "stdout": {"type": "string"}
                },
            },
            risk_level=RiskLevel.HIGH,
            requires_human_approval=True,
        )

    def _run(self, **kwargs: Any) -> ToolResult:
        command = kwargs.get("command", "")
        if not command:
            return ToolResult(success=False, data=None, evidence=None, error_message="Missing 'command'.")

        try:
            output = self.fs_plugin.exec(command)
            error_prefixes = ("CRITICAL ERROR:", "ERROR:", "SECURITY VIOLATION:")
            if any(output.strip().startswith(prefix) for prefix in error_prefixes):
                return ToolResult(success=False, data=None, evidence=output, error_message=output)

            return ToolResult(
                success=True,
                data={"stdout": output},
                evidence=f"Command '{command}' executed cleanly in sandbox.",
                error_message=None,
            )
        except Exception as exc:
            return ToolResult(success=False, data=None, evidence=None, error_message=str(exc))
