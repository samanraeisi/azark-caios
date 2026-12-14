"""
Single-purpose Grep Search Tool for AZARK OS.
Performs regex and string search across workspace files without shell dependency.
"""

import re
from pathlib import Path
from typing import Any, List, Dict
from core.tools.base import BaseTool
from core.tools.schemas import ToolContract, ToolResult, RiskLevel


class GrepSearchTool(BaseTool):
    """Safe, read-only text and regex pattern search across workspace files."""

    def __init__(self, workspace_root: Path = Path("./azark_workspace")):
        self.workspace_root = workspace_root.resolve()
        self.workspace_root.mkdir(parents=True, exist_ok=True)
        super().__init__()

    @property
    def name(self) -> str:
        return "grep_search"

    @property
    def contract(self) -> ToolContract:
        return ToolContract(
            name=self.name,
            description="Searches for text or regex patterns in workspace files. Read-only operation.",
            input_schema={
                "type": "object",
                "properties": {
                    "pattern": {"type": "string", "description": "Regex or keyword pattern to search"},
                    "relative_path": {"type": "string", "description": "Subdirectory to restrict search, defaults to root"},
                },
                "required": ["pattern"],
            },
            output_schema={
                "type": "object",
                "properties": {
                    "matches": {"type": "array", "items": {"type": "object"}}
                },
            },
            risk_level=RiskLevel.LOW,
            requires_human_approval=False,
        )

    def _run(self, **kwargs: Any) -> ToolResult:
        pattern_str = kwargs.get("pattern", "")
        rel_path = kwargs.get("relative_path", ".")
        if not pattern_str:
            return ToolResult(success=False, data=None, evidence=None, error_message="Missing 'pattern'.")

        target_dir = (self.workspace_root / rel_path).resolve()
        if not target_dir.is_relative_to(self.workspace_root):
            return ToolResult(success=False, data=None, evidence=None, error_message="Access denied: Path traversal.")

        try:
            regex = re.compile(pattern_str)
        except re.error as err:
            return ToolResult(success=False, data=None, evidence=None, error_message=f"Invalid regex: {err}")

        matches: List[Dict[str, Any]] = []
        try:
            for file_path in target_dir.rglob("*"):
                if file_path.is_file() and not file_path.name.startswith("."):
                    try:
                        content = file_path.read_text(encoding="utf-8", errors="ignore")
                        for idx, line in enumerate(content.splitlines(), start=1):
                            if regex.search(line):
                                matches.append({
                                    "file": str(file_path.relative_to(self.workspace_root)),
                                    "line_number": idx,
                                    "line_content": line.strip()[:200],
                                })
                    except Exception:
                        continue

            return ToolResult(
                success=True,
                data={"matches": matches, "total_matches": len(matches)},
                evidence=f"Pattern '{pattern_str}' found in {len(matches)} occurrences.",
                error_message=None,
            )
        except Exception as exc:
            return ToolResult(success=False, data=None, evidence=None, error_message=str(exc))
