import re
from enum import Enum
from pathlib import Path
from typing import Any, Dict, List, Optional
from pydantic import BaseModel, Field
from plugins.file_system import FileSystemPlugin

class ToolRiskLevel(str, Enum):
    LOW = "LOW"
    MEDIUM = "MEDIUM"
    HIGH = "HIGH"
    CRITICAL = "CRITICAL"

class ImmutableToolContract(BaseModel):
    name: str
    risk_level: ToolRiskLevel
    requires_human_approval: bool
    description: str

class StructuredToolOutput(BaseModel):
    tool_name: str
    status: str = Field(..., pattern="^(success|error|blocked)$")
    error_code: Optional[str] = None
    data: Any = None
    message: str

class BaseCapabilityTool:
    def __init__(self, workspace_dir: str):
        self.fs = FileSystemPlugin(workspace_dir=workspace_dir)

class ReadFileTool(BaseCapabilityTool):
    contract = ImmutableToolContract(name="read_file_tool", risk_level=ToolRiskLevel.LOW, requires_human_approval=False, description="Read file")
    def execute(self, path: str) -> Dict[str, Any]:
        res = self.fs.read_file(path)
        if res.startswith("CRITICAL ERROR:"):
            return StructuredToolOutput(tool_name=self.contract.name, status="blocked", error_code="PATH_TRAVERSAL_DENIED", message=res).model_dump()
        return StructuredToolOutput(tool_name=self.contract.name, status="success", data=res, message="Read ok").model_dump()

class GrepSearchTool(BaseCapabilityTool):
    contract = ImmutableToolContract(name="grep_search_tool", risk_level=ToolRiskLevel.LOW, requires_human_approval=False, description="Grep search")
    def execute(self, pattern: str, path: str = "") -> Dict[str, Any]:
        try:
            target_dir = self.fs._resolve_safe_path(path)
            regex = re.compile(pattern)
            matches = []
            files = [target_dir] if target_dir.is_file() else list(target_dir.rglob("*"))
            base = Path(self.fs.workspace_dir).resolve()
            for f in files:
                if f.is_file() and not any(p.startswith(".") for p in f.parts):
                    try:
                        for idx, line in enumerate(f.read_text(encoding="utf-8", errors="ignore").splitlines(), 1):
                            if regex.search(line):
                                matches.append({"file": str(f.relative_to(base)), "line": idx, "snippet": line.strip()[:150]})
                                if len(matches) >= 20: break
                    except Exception: continue
                if len(matches) >= 20: break
            return StructuredToolOutput(tool_name=self.contract.name, status="success", data=matches, message=f"Matches: {len(matches)}").model_dump()
        except PermissionError as pe:
            return StructuredToolOutput(tool_name=self.contract.name, status="blocked", error_code="PATH_TRAVERSAL_DENIED", message=str(pe)).model_dump()

class WriteFileTool(BaseCapabilityTool):
    contract = ImmutableToolContract(name="write_file_tool", risk_level=ToolRiskLevel.MEDIUM, requires_human_approval=True, description="Write file")
    def execute(self, path: str, content: str = "") -> Dict[str, Any]:
        res = self.fs.write_file(path=path, content=content)
        if res.startswith("CRITICAL ERROR:"):
            return StructuredToolOutput(tool_name=self.contract.name, status="blocked", error_code="PATH_TRAVERSAL_DENIED", message=res).model_dump()
        return StructuredToolOutput(tool_name=self.contract.name, status="success", data={"path": path}, message=res).model_dump()

class TerminalExecTool(BaseCapabilityTool):
    contract = ImmutableToolContract(name="terminal_exec_tool", risk_level=ToolRiskLevel.HIGH, requires_human_approval=True, description="Execute command")
    def execute(self, command: str) -> Dict[str, Any]:
        res = self.fs.exec(command)
        if res.startswith("CRITICAL ERROR:"):
            return StructuredToolOutput(tool_name=self.contract.name, status="blocked", error_code="SANDBOX_POLICY_VIOLATION", message=res).model_dump()
        return StructuredToolOutput(tool_name=self.contract.name, status="success", data=res, message="Exec ok").model_dump()
