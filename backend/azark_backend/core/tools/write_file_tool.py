"""
Single-purpose Write File Tool for AZARK OS.
Provides controlled file writing within the sandboxed workspace.
"""

from pathlib import Path
from typing import Any
from core.tools.base import BaseTool
from core.tools.schemas import ToolContract, ToolResult, RiskLevel
from plugins.file_system import FileSystemPlugin


class WriteFileTool(BaseTool):
    """Tool for creating or modifying files within the sandboxed workspace."""

    def __init__(self, workspace_root: Path = Path("./azark_workspace")):
        self.workspace_root = workspace_root.resolve()
        self.fs_plugin = FileSystemPlugin(workspace_dir=str(self.workspace_root))
        super().__init__()

    @property
    def name(self) -> str:
        return "write_file"

    @property
    def contract(self) -> ToolContract:
        return ToolContract(
            name=self.name,
            description="Writes or overwrites text content to a file inside the sandboxed workspace.",
            input_schema={
                "type": "object",
                "properties": {
                    "path": {"type": "string", "description": "Relative path to target file"},
                    "content": {"type": "string", "description": "Text content to write"},
                },
                "required": ["path", "content"],
            },
            output_schema={
                "type": "object",
                "properties": {
                    "status": {"type": "string"}
                },
            },
            risk_level=RiskLevel.MEDIUM,
            requires_human_approval=True,
        )

    def _run(self, **kwargs: Any) -> ToolResult:
        path = kwargs.get("path") or ""
        content = kwargs.get("content", "")
        if not path:
            return ToolResult(success=False, data=None, evidence=None, error_message="Missing 'path'.")

        try:
            res = self.fs_plugin.write_file(path=path, content=content)
            if res.startswith("CRITICAL ERROR:") or res.startswith("ERROR:"):
                return ToolResult(success=False, data=None, evidence=res, error_message=res)

            return ToolResult(
                success=True,
                data={"status": "written", "path": path},
                evidence=f"File '{path}' written successfully ({len(content)} bytes).",
                error_message=None,
            )
        except Exception as exc:
            return ToolResult(success=False, data=None, evidence=None, error_message=str(exc))
