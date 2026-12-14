"""
AZARK OS — OpenCode Workspace Inspection & File Access Tool (P0 Hardened).
Provides workspace-confined filesystem inspection, guarded file updates,
and shared memory status while strictly blocking direct host shell execution.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Optional

from core.memory.shm_bridge import SharedMemoryBridge
from core.tools.base import BaseTool
from core.tools.schemas import RiskLevel, ToolContract, ToolResult


class OpenCodeTool(BaseTool):
    """Workspace-confined code inspection tool with P0 host shell execution disabled."""

    def __init__(self, workspace_root: Optional[str] = None) -> None:
        super().__init__()
        self.workspace_root = Path(workspace_root or Path.cwd()).resolve()
        self._contract = ToolContract(
            name="opencode_engine",
            description=(
                "Inspects and updates files strictly within the AZARK workspace "
                "and queries /dev/shm status. Direct host shell execution is disabled."
            ),
            risk_level=RiskLevel.HIGH,
            requires_human_approval=True,
            input_schema={
                "type": "object",
                "properties": {
                    "action": {"type": "string", "enum": ["read", "write", "exec", "shm_dump"]},
                    "target_path": {"type": "string"},
                    "content": {"type": "string"},
                    "command": {"type": "string"},
                },
                "required": ["action"],
            },
            output_schema={
                "type": "object",
                "properties": {
                    "success": {"type": "boolean"},
                    "data": {"type": "object"},
                },
            },
        )

    @property
    def name(self) -> str:
        return "opencode_engine"

    @property
    def contract(self) -> ToolContract:
        return self._contract

    def _resolve_safe_path(self, target_path: Optional[str]) -> Path:
        if not target_path or not isinstance(target_path, str):
            raise ValueError("Missing or invalid 'target_path'.")
        candidate = (self.workspace_root / target_path.lstrip("/")).resolve()
        try:
            candidate.relative_to(self.workspace_root)
        except ValueError as exc:
            raise ValueError(
                f"Security Error: Path traversal outside workspace blocked ({target_path})."
            ) from exc
        return candidate

    def _run(self, **kwargs: Any) -> ToolResult:
        action = kwargs.get("action")
        target_path = kwargs.get("target_path")
        content = kwargs.get("content", "")

        try:
            if action == "read":
                p = self._resolve_safe_path(target_path)
                if not p.exists():
                    return ToolResult(
                        success=False,
                        data={"error": f"File not found: {target_path}"},
                        evidence={"target_path": target_path},
                    )

                text = p.read_text(encoding="utf-8", errors="ignore")
                if len(text) > 1024 * 1024:
                    block_id = SharedMemoryBridge.write_buffer("file_read", text)
                    return ToolResult(
                        success=True,
                        data={"shm_pointer": block_id, "size": len(text)},
                        evidence={"mode": "shm_mmap", "bytes": len(text)},
                    )
                return ToolResult(
                    success=True,
                    data={"content": text[:5000], "total_length": len(text)},
                    evidence={"bytes_read": len(text)},
                )

            elif action == "write":
                p = self._resolve_safe_path(target_path)
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_text(content, encoding="utf-8")
                return ToolResult(
                    success=True,
                    data={"status": "written", "path": str(p)},
                    evidence={"bytes_written": len(content)},
                )

            elif action == "exec":
                return ToolResult(
                    success=False,
                    data={
                        "error": (
                            "Direct host shell execution is disabled by AZARK OS P0 security policy. "
                            "Use bounded diagnostic tools or sandboxed execution."
                        )
                    },
                    evidence={"blocked_by": "p0_host_shell_policy", "action": "exec"},
                    error_message="Direct host shell execution is disabled by AZARK OS P0 security policy.",
                )

            elif action == "shm_dump":
                status = SharedMemoryBridge.get_shm_status()
                return ToolResult(
                    success=True,
                    data=status,
                    evidence={"mount": status.get("mount_point", "/dev/shm")},
                )

            return ToolResult(
                success=False,
                data={"error": f"Unknown action: {action}"},
                evidence={"invalid_action": str(action)},
            )

        except Exception as err:
            return ToolResult(
                success=False,
                data={"error": str(err)},
                evidence={"exception": err.__class__.__name__},
                error_message=str(err),
            )
