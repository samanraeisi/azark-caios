"""
Single-purpose Read File Tool for AZARK OS.
Provides sandboxed, read-only file access.
"""

from pathlib import Path
from typing import Any
from core.tools.base import BaseTool
from core.tools.schemas import ToolContract, ToolResult, RiskLevel
from plugins.file_system import FileSystemPlugin


class ReadFileTool(BaseTool):
    """Tool for reading file contents safely within the sandboxed workspace."""

    def __init__(self, workspace_root: Path = Path("./azark_workspace")):
        self.workspace_root = workspace_root.resolve()
        self.fs_plugin = FileSystemPlugin(workspace_dir=str(self.workspace_root))
        super().__init__()

    @property
    def name(self) -> str:
        return "read_file"

    @property
    def contract(self) -> ToolContract:
        return ToolContract(
            name=self.name,
            description="Reads the text content of a file located within the authorized workspace.",
            input_schema={
                "type": "object",
                "properties": {
                    "path": {"type": "string", "description": "Relative path to target file"}
                },
                "required": ["path"],
            },
            output_schema={
                "type": "object",
                "properties": {
                    "content": {"type": "string"}
                },
            },
            risk_level=RiskLevel.LOW,
            requires_human_approval=False,
        )

    def _run(self, **kwargs: Any) -> ToolResult:
        path = kwargs.get("path") or kwargs.get("file_path") or ""
        if not path:
            return ToolResult(
                success=False,
                data=None,
                evidence=None,
                error_message="Missing required parameter 'path'.",
            )
        try:
            content = self.fs_plugin.read_file(path)
            if content.startswith("CRITICAL ERROR:") or content.startswith("ERROR:"):
                return ToolResult(success=False, data=None, evidence=content, error_message=content)

            return ToolResult(
                success=True,
                data={"content": content},
                evidence=f"File '{path}' read successfully ({len(content)} characters).",
                error_message=None,
            )
        except Exception as exc:
            return ToolResult(success=False, data=None, evidence=None, error_message=str(exc))
