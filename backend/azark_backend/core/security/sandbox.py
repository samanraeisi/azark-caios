"""Rootless process isolation and policy-enforced subprocess execution."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Mapping, Optional, Sequence


_SECRET_ENV_NAMES = (
    "AZARK_ADMIN_KEY",
    "AZARK_STEP_UP_TOTP_SECRET",
)


def sanitize_environment(environment: Mapping[str, str]) -> dict[str, str]:
    """Returns an environment without known credentials or secret-suffixed values."""
    sanitized = {}
    for key, value in environment.items():
        normalized = key.upper()
        if (
            normalized in _SECRET_ENV_NAMES
            or normalized.endswith(("_API_KEY", "_TOKEN", "_SECRET"))
        ):
            continue
        sanitized[key] = value
    return sanitized


class ExecutionSandbox:
    """Builds bwrap invocations on Linux and guards subprocesses on other hosts."""

    def __init__(
        self,
        workspace: str | os.PathLike[str],
        *,
        require_os_sandbox: bool = False,
        bwrap_path: Optional[str] = None,
        platform: Optional[str] = None,
        environ: Optional[Mapping[str, str]] = None,
    ):
        self.workspace = Path(workspace).expanduser().resolve()
        if not self.workspace.is_dir():
            raise ValueError("Execution sandbox workspace must be an existing directory.")
        self.require_os_sandbox = require_os_sandbox
        self.platform = platform or sys.platform
        self.bwrap_path = (
            shutil.which("bwrap")
            if bwrap_path is None and self.platform.startswith("linux")
            else bwrap_path
        )
        self.environ = dict(os.environ if environ is None else environ)

    def build_environment(
        self,
        extra_environment: Optional[Mapping[str, str]] = None,
    ) -> dict[str, str]:
        merged = dict(self.environ)
        if extra_environment:
            merged.update(extra_environment)
        return sanitize_environment(merged)

    def build_command(
        self,
        argv: Sequence[str],
        *,
        workspace: Optional[str | os.PathLike[str]] = None,
    ) -> list[str]:
        """Builds argv without shell interpolation for deterministic policy checks."""
        if not argv or any(not isinstance(arg, str) or "\x00" in arg for arg in argv):
            raise ValueError("Sandbox commands must be a non-empty sequence of valid strings.")
        root = Path(workspace).expanduser().resolve() if workspace is not None else self.workspace
        if root != self.workspace:
            raise PermissionError("Commands are restricted to the configured mission workspace.")

        if self.platform.startswith("linux") and self.bwrap_path:
            command = [
                self.bwrap_path,
                "--unshare-net",
                "--unshare-pid",
                "--die-with-parent",
                "--new-session",
                "--ro-bind-try", "/usr", "/usr",
                "--ro-bind-try", "/lib", "/lib",
                "--ro-bind-try", "/lib64", "/lib64",
                "--ro-bind-try", "/bin", "/bin",
                "--proc", "/proc",
                "--dev", "/dev",
                "--tmpfs", "/tmp",
            ]
            home = Path.home().resolve()
            home_posix = home.as_posix()
            if home_posix != "/":
                home_parts = Path(home_posix).parts
                current = ""
                for part in home_parts:
                    current = f"{current}/{part}" if current else part
                    command.extend(["--dir", current])
                for private_dir in (".ssh", ".gnupg", ".aws"):
                    private_path = f"{home_posix}/{private_dir}"
                    command.extend(["--dir", private_path, "--tmpfs", private_path])
            command.extend(
                [
                    "--dir", "/var",
                    "--dir", "/var/run",
                    "--tmpfs", "/var/run",
                    "--bind", str(root), str(root),
                    "--ro-bind-try", "/dev/null", str(root / ".env"),
                    "--chdir", str(root),
                    "--",
                    *argv,
                ]
            )
            return command

        if self.require_os_sandbox and self.platform.startswith("linux"):
            raise RuntimeError("OS sandboxing was required, but bubblewrap (bwrap) is unavailable.")
        return list(argv)

    def run(
        self,
        argv: Sequence[str],
        *,
        timeout: Optional[float] = None,
        extra_environment: Optional[Mapping[str, str]] = None,
        **kwargs,
    ) -> subprocess.CompletedProcess:
        """Runs an argv-only command with workspace cwd and a sanitized environment."""
        if "shell" in kwargs or "cwd" in kwargs or "env" in kwargs:
            raise ValueError("Shell, cwd, and env overrides are controlled by ExecutionSandbox.")
        command = self.build_command(argv)
        return subprocess.run(
            command,
            cwd=str(self.workspace),
            env=self.build_environment(extra_environment),
            timeout=timeout,
            shell=False,
            **kwargs,
        )
