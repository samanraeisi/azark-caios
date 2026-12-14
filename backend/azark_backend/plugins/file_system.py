from pathlib import Path
import os
import logging
from plugins.base import BasePlugin

logger = logging.getLogger("AZARK.Plugins.FileSystem")

class FileSystemPlugin(BasePlugin):
    """
    Core Engineering Tool: Gives agents physical access to read/write files 
    within a strictly isolated sandbox environment.
    """
    
    def __init__(self, workspace_dir="azark_workspace"):
        self.name = "FileSystem"
        # Create an absolute path for the secure sandbox
        self.workspace_dir = os.path.abspath(workspace_dir)
        os.makedirs(self.workspace_dir, exist_ok=True)
        self.event_bus = None

    def initialize(self, event_bus) -> None:
        self.event_bus = event_bus
        logger.info(f"FileSystemPlugin initialized. Sandbox locked at: {self.workspace_dir}")

    def get_tool_schemas(self):
        """Exposes the file manipulation tools to the LLM."""
        return [
            {
                "type": "function",
                "function": {
                    "name": "write_file",
                    "description": "Creates or overwrites a file with the given content in the safe workspace. Use this to save code.",
                    "parameters": {
                        "type": "object",
                        "properties": {
                            "filename": {
                                "type": "string", 
                                "description": "Name of the file with extension (e.g., app.py, index.html)"
                            },
                            "content": {
                                "type": "string", 
                                "description": "The exact source code or text to write into the file"
                            }
                        },
                        "required": ["filename", "content"]
                    }
                }
            }
        ]

    def execute_tool(self, tool_name: str, kwargs: dict) -> str:
        """Routes the LLM's tool request to the physical execution method."""
        if tool_name == "write_file":
            return self._write_file(kwargs.get("filename"), kwargs.get("content"))
        return f"System Error: Tool '{tool_name}' not recognized in FileSystemPlugin."

    def _resolve_safe_path(self, path: str) -> Path:
        """Resolves target path, dereferencing symlinks and enforcing workspace boundary."""
        if not path:
            return Path(self.workspace_dir).resolve()
        base = Path(self.workspace_dir).resolve()
        target = (base / path).resolve()
        if not target.is_relative_to(base):
            raise PermissionError(f"Path traversal denied: '{path}' escapes workspace '{base}'")
        return target

    def write_file(self, path: str = None, content: str = "", filename: str = None, **kwargs) -> str:
        target = path or filename or kwargs.get("path") or kwargs.get("filename") or ""
        return self._write_file(filename=target, content=content)

    def _write_file(self, filename: str, content: str) -> str:
        """Safely writes file to disk using canonical path verification."""
        try:
            safe_path = self._resolve_safe_path(filename)
            safe_path.parent.mkdir(parents=True, exist_ok=True)
            with open(safe_path, "w", encoding="utf-8") as f:
                f.write(content)
            logger.info(f"Successfully wrote file: {filename}")
            return f"Success: File '{filename}' has been physically saved to the workspace."
        except PermissionError as pe:
            logger.warning(f"Security Breach Attempt: {str(pe)}")
            return f"CRITICAL ERROR: Access denied. {str(pe)}"
        except Exception as e:
            logger.error(f"Failed to write file '{filename}': {str(e)}")
            return f"Error writing file: {str(e)}"

    def list_files(self, path: str = "") -> list:
        """Lists files safely inside workspace without symlink escapes."""
        try:
            safe_path = self._resolve_safe_path(path)
            if not safe_path.exists():
                return [f"Error: Path '{path}' does not exist."]
            if safe_path.is_file():
                return [safe_path.name]
            return [p.name for p in safe_path.iterdir()]
        except PermissionError as pe:
            return [f"CRITICAL ERROR: {str(pe)}"]
        except Exception as e:
            return [f"Error listing files: {str(e)}"]

    def read_file(self, path: str) -> str:
        """Reads file content safely enforcing workspace boundaries."""
        try:
            safe_path = self._resolve_safe_path(path)
            if not safe_path.exists():
                return f"Error: File '{path}' does not exist."
            with open(safe_path, "r", encoding="utf-8") as f:
                return f.read()
        except PermissionError as pe:
            return f"CRITICAL ERROR: {str(pe)}"
        except Exception as e:
            return f"Error reading file: {str(e)}"

    def exec(self, command: str) -> str:
        """Executes authorized shell commands without shell=True in an isolated workspace."""
        import subprocess
        import shlex

        ALLOWED_BINARIES = {
            "python", "python3", "pytest", "git", "ls", "dir",
            "cat", "mkdir", "echo", "pwd", "touch", "tree"
        }
        FORBIDDEN_OPERATORS = {"|", ";", "&", "&&", "||", "`", "$", ">", ">>", "<"}

        try:
            if not command or not command.strip():
                return "ERROR: Empty command."

            # Check for shell chain operators
            tokens = shlex.split(command)
            if not tokens:
                return "ERROR: Invalid command syntax."

            for token in tokens:
                if any(op in token for op in FORBIDDEN_OPERATORS):
                    return "CRITICAL ERROR: Command chaining, piping, and redirection operators are strictly forbidden."

            binary = tokens[0]
            if binary not in ALLOWED_BINARIES:
                return f"CRITICAL ERROR: Command '{binary}' is not in the authorized sandbox allowlist."

            safe_cwd = str(self._resolve_safe_path(""))
            result = subprocess.run(
                tokens,
                cwd=safe_cwd,
                shell=False,
                capture_output=True,
                text=True,
                timeout=30
            )

            if result.returncode == 0:
                return result.stdout.strip() if result.stdout else "Command executed successfully with no output."
            return f"ERROR: Command failed (code {result.returncode}): {result.stderr.strip()}"
        except PermissionError as pe:
            return f"CRITICAL ERROR: {str(pe)}"
        except Exception as e:
            return f"CRITICAL ERROR during execution: {str(e)}"

