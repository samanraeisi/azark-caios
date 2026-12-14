import os
import subprocess
import logging
from typing import List, Optional
from nexus.domain.providers import WorkspaceProvider

logger = logging.getLogger("AZARK.Adapters.LocalWorkspace")

class LocalWorkspaceAdapter(WorkspaceProvider):
    """
    Local implementation of the WorkspaceProvider.
    Enforces a strict base_path sandbox to prevent directory traversal outside the workspace.
    """
    def __init__(self, base_path: str):
        self.base_path = os.path.abspath(base_path)
        os.makedirs(self.base_path, exist_ok=True)
        logger.info(f"LocalWorkspace initialized securely at {self.base_path}")

    def _resolve_path(self, path: str) -> str:
        """Resolves path and enforces sandbox security boundary."""
        # Strip leading slashes to ensure it's treated as relative to base_path
        clean_path = path.lstrip("/\\")
        resolved = os.path.abspath(os.path.join(self.base_path, clean_path))
        if not resolved.startswith(self.base_path):
            raise ValueError(f"Security Error: Path traversal attempt outside workspace blocked. ({path})")
        return resolved

    def read_file(self, path: str) -> str:
        target = self._resolve_path(path)
        with open(target, 'r', encoding='utf-8') as f:
            return f.read()

    def write_file(self, path: str, content: str) -> None:
        target = self._resolve_path(path)
        os.makedirs(os.path.dirname(target), exist_ok=True)
        with open(target, 'w', encoding='utf-8') as f:
            f.write(content)

    def exec(self, command: str, timeout: Optional[float] = 30.0) -> str:
        """Fail-closed guard: direct host shell execution is disabled by AZARK OS P0 policy."""
        logger.warning("Blocked direct host shell execution attempt in LocalWorkspaceAdapter: %s", command)
        return (
            "ERROR: Direct host shell execution is disabled by AZARK OS P0 security policy. "
            "Use bounded diagnostic tools or sandboxed execution."
        )

    def list_files(self, path: str) -> List[str]:
        target = self._resolve_path(path)
        if not os.path.isdir(target):
            raise NotADirectoryError(f"Path is not a directory: {path}")
        return os.listdir(target)
