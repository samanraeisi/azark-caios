from pathlib import Path
import os
import shlex
import subprocess
import logging
from typing import Any, Dict

from core.tools.base import BaseTool
from core.tools.schemas import ToolContract, ToolResult, RiskLevel

logger = logging.getLogger("SystemTools")

# ---------------------------------------------------------
# 1. FILE SYSTEM TOOL
# ---------------------------------------------------------

class FileSystemTool(BaseTool):
    """
    Provides the Agent with the ability to read from and write to the local file system.
    Restricted to specific workspace directories to prevent unauthorized system access.
    """

    @property
    def name(self) -> str:
        return "file_system_tool"

    @property
    def contract(self) -> ToolContract:
        return ToolContract(
            name=self.name,
            description="Reads or writes files in the designated OS workspace. Use this to inspect code or save generated artifacts.",
            input_schema={
                "type": "object",
                "properties": {
                    "action": {"type": "string", "enum": ["read", "write"]},
                    "file_path": {"type": "string", "description": "Relative path to the file (e.g., 'workspace/data.json')"},
                    "content": {"type": "string", "description": "Content to write (Only required if action is 'write')"}
                },
                "required": ["action", "file_path"]
            },
            output_schema={
                "type": "object",
                "properties": {
                    "content": {"type": "string", "description": "The content read from the file, or a success message."}
                }
            },
            risk_level=RiskLevel.MEDIUM,
            requires_human_approval=False
        )

    def _run(self, **kwargs) -> ToolResult:
        action = kwargs.get("action")
        file_path = kwargs.get("file_path")
        content = kwargs.get("content", "")

        # Security Sandbox: Ensure paths don't escape the project directory (e.g., preventing '../../etc/passwd')
        safe_base_path = Path(__file__).resolve().parents[3]
        target_path_obj = (safe_base_path / file_path).resolve()
        target_path = str(target_path_obj)

        if not target_path_obj.is_relative_to(safe_base_path):
            return ToolResult(
                success=False,
                data=None,
                evidence=None,
                error_message="Security Violation: Attempted to access files outside the designated workspace."
            )

        try:
            if action == "read":
                if not os.path.exists(target_path):
                    raise FileNotFoundError(f"File not found: {file_path}")
                
                with open(target_path, "r", encoding="utf-8") as f:
                    file_data = f.read()
                    
                return ToolResult(
                    success=True,
                    data={"content": file_data},
                    evidence={"file_path": target_path, "bytes_read": len(file_data)}
                )
                
            elif action == "write":
                # Ensure directory exists
                os.makedirs(os.path.dirname(target_path), exist_ok=True)
                
                with open(target_path, "w", encoding="utf-8") as f:
                    f.write(content)
                    
                return ToolResult(
                    success=True,
                    data={"message": f"Successfully wrote to {file_path}"},
                    evidence={"file_path": target_path, "bytes_written": len(content)}
                )
            else:
                raise ValueError(f"Unsupported action: {action}")

        except Exception as e:
            return ToolResult(
                success=False,
                data=None,
                evidence=None,
                error_message=str(e)
            )


# ---------------------------------------------------------
# 2. SYSTEM TERMINAL TOOL
# ---------------------------------------------------------

class SystemTerminalTool(BaseTool):
    """
    Executes shell commands on the host operating system.
    This is a HIGH risk tool and requires strict evidence gathering.
    """

    @property
    def name(self) -> str:
        return "system_terminal_tool"

    @property
    def contract(self) -> ToolContract:
        return ToolContract(
            name=self.name,
            description="Executes a shell command on the host OS. Useful for running tests, git commands, or script execution.",
            input_schema={
                "type": "object",
                "properties": {
                    "command": {"type": "string", "description": "The exact shell command to execute."}
                },
                "required": ["command"]
            },
            output_schema={
                "type": "object",
                "properties": {
                    "stdout": {"type": "string", "description": "Standard output of the command."},
                    "stderr": {"type": "string", "description": "Standard error of the command."},
                    "return_code": {"type": "integer", "description": "Exit code (0 means success)."}
                }
            },
            risk_level=RiskLevel.HIGH, # Flagged as HIGH risk for the evaluator
            requires_human_approval=True  # Enforced by P0 Zero-Trust policy
        )

    def _run(self, **kwargs) -> ToolResult:
        command = kwargs.get("command")
        
        if not command:
            return ToolResult(
                success=False,
                data=None,
                evidence=None,
                error_message="No command provided."
            )

        logger.info(f"Executing Terminal Command: {command}")
        
        forbidden_tokens = (";", "&&", "||", "|", "`", "$(", ">", "<", "\n")
        if any(tok in command for tok in forbidden_tokens):
            return ToolResult(
                success=False,
                data=None,
                evidence={"blocked_by": "p0_shell_metacharacter_guard", "command": command},
                error_message="Shell metacharacters and command chaining are blocked by AZARK OS P0 policy.",
            )

        try:
            argv = shlex.split(command)
        except ValueError as exc:
            return ToolResult(
                success=False,
                data=None,
                evidence={"blocked_by": "p0_command_parse_error"},
                error_message=f"Invalid command syntax: {exc}",
            )

        allowed_binaries = {"echo", "pwd", "ls", "git", "pytest", "python", "python3"}
        if not argv or Path(argv[0]).stem.lower() not in allowed_binaries:
            return ToolResult(
                success=False,
                data=None,
                evidence={"blocked_by": "p0_binary_allowlist", "binary": argv[0] if argv else ""},
                error_message="Command binary is not permitted under AZARK OS P0 host-shell policy.",
            )

        try:
            # Execute bounded allowlisted command without invoking a host shell
            process = subprocess.run(
                argv,
                shell=False,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=30,
            )
            
            is_success = process.returncode == 0
            
            # The 'evidence' contains the raw, verifiable terminal output
            evidence_payload = {
                "command": command,
                "return_code": process.returncode,
                "stdout": process.stdout.strip(),
                "stderr": process.stderr.strip()
            }
            
            return ToolResult(
                success=is_success,
                data=evidence_payload,
                evidence=evidence_payload,
                error_message=process.stderr.strip() if not is_success else None
            )
            
        except subprocess.TimeoutExpired:
            return ToolResult(
                success=False,
                data=None,
                evidence={"command": command, "error": "TimeoutExpired"},
                error_message="Command execution timed out after 30 seconds."
            )
        except Exception as e:
            return ToolResult(
                success=False,
                data=None,
                evidence={"command": command, "error": str(e)},
                error_message=str(e)
            )