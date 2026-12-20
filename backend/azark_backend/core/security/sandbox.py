"""Rootless process isolation and policy-enforced subprocess execution."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any, Mapping, Optional, Sequence

from core.security.flowsh_guard import (
    FlowshCommandGuard,
    SecurityLabel,
    coerce_security_label,
    is_tainted_label,
)


_SECRET_ENV_NAMES = (
    "AZARK_ADMIN_KEY",
    "AZARK_STEP_UP_TOTP_SECRET",
)

# Execution profiles: write-capable profiles always require OS isolation on
# Linux (fail closed when bubblewrap is absent); diagnostics stay opt-in.
PROFILE_BUILDER = "builder"
PROFILE_UNTRUSTED_WRITE = "untrusted_write"
PROFILE_READONLY_DIAGNOSTIC = "readonly_diagnostic"
WRITE_CAPABLE_PROFILES = frozenset({PROFILE_BUILDER, PROFILE_UNTRUSTED_WRITE})
READONLY_PROFILES = frozenset({PROFILE_READONLY_DIAGNOSTIC})
KNOWN_EXECUTION_PROFILES = WRITE_CAPABLE_PROFILES | READONLY_PROFILES


def normalize_execution_profile(value: Any) -> Optional[str]:
    """Normalize/validate an execution profile (None means legacy default)."""
    if value is None:
        return None
    normalized = str(value).strip().lower()
    if normalized not in KNOWN_EXECUTION_PROFILES:
        raise ValueError(
            f"Unknown execution profile {value!r}; expected one of "
            f"{sorted(KNOWN_EXECUTION_PROFILES)}."
        )
    return normalized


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
        require_os_sandbox: Optional[bool] = None,
        diagnostic_readonly_mode: bool = False,
        bwrap_path: Optional[str] = None,
        platform: Optional[str] = None,
        environ: Optional[Mapping[str, str]] = None,
        flowsh_guard: Optional[FlowshCommandGuard] = None,
        session_taint: Any = None,
        session_label: Any = None,
        staging_dir: Optional[str | os.PathLike[str]] = None,
        execution_profile: Optional[str] = None,
    ):
        self.workspace = Path(workspace).expanduser().resolve()
        if not self.workspace.is_dir():
            raise ValueError("Execution sandbox workspace must be an existing directory.")
        self.execution_profile = normalize_execution_profile(execution_profile)
        self.diagnostic_readonly_mode = bool(diagnostic_readonly_mode)
        if self.diagnostic_readonly_mode:
            if self.execution_profile in WRITE_CAPABLE_PROFILES:
                raise ValueError(
                    "diagnostic_readonly_mode cannot be combined with a "
                    "write-capable execution profile."
                )
            if require_os_sandbox is True:
                raise ValueError(
                    "diagnostic_readonly_mode conflicts with require_os_sandbox=True."
                )
            if self.execution_profile is None:
                self.execution_profile = PROFILE_READONLY_DIAGNOSTIC
        # OS sandboxing is mandatory by default for standard/Builder/
        # untrusted execution. The only opt-out is the explicitly named
        # diagnostic read-only mode (or the readonly_diagnostic profile);
        # silently running unsandboxed on the host is never the default.
        if require_os_sandbox is None:
            resolved_require = self.execution_profile not in READONLY_PROFILES
        elif require_os_sandbox:
            resolved_require = True
        else:
            if not self.diagnostic_readonly_mode and (
                self.execution_profile not in READONLY_PROFILES
            ):
                raise ValueError(
                    "require_os_sandbox=False requires the explicit opt-in "
                    "diagnostic_readonly_mode=True; use a sandboxed profile "
                    "for write-capable or network execution."
                )
            resolved_require = False
        # Write-capable/builder profiles are always OS-sandbox mandatory,
        # even if a caller attempted to opt out above.
        self.require_os_sandbox = bool(resolved_require) or (
            self.execution_profile in WRITE_CAPABLE_PROFILES
        )
        self.platform = platform or sys.platform
        self.bwrap_path = (
            shutil.which("bwrap")
            if bwrap_path is None and self.platform.startswith("linux")
            else bwrap_path
        )
        self.environ = dict(os.environ if environ is None else environ)
        self.flowsh_guard = flowsh_guard
        raw_session_taint = session_label if session_label is not None else session_taint
        self.session_taint: SecurityLabel = (
            coerce_security_label(raw_session_taint)
            if raw_session_taint is not None
            else (
                coerce_security_label(getattr(flowsh_guard, "session_label", SecurityLabel()))
                if flowsh_guard is not None
                else SecurityLabel()
            )
        )
        self.staging_dir: Optional[Path] = (
            Path(staging_dir).expanduser().resolve() if staging_dir is not None else None
        )
        self._last_command_metadata: dict[str, Any] = {}

    @property
    def is_write_capable(self) -> bool:
        return self.execution_profile in WRITE_CAPABLE_PROFILES

    @property
    def session_is_tainted(self) -> bool:
        return is_tainted_label(self.session_taint)

    @property
    def last_command_metadata(self) -> dict[str, Any]:
        return dict(self._last_command_metadata)

    def set_session_taint(self, label: Any) -> SecurityLabel:
        self.session_taint = coerce_security_label(label)
        return self.session_taint

    def _flowsh_preflight(
        self,
        argv: Sequence[str],
        root: Path,
        *,
        propagate: bool = False,
    ) -> None:
        if self.flowsh_guard is None:
            return
        self.flowsh_guard.check(
            list(argv),
            cwd=root,
            session_label=self.session_taint,
            propagate=propagate,
        )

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
        allow_network: bool = False,
        network: Optional[bool] = None,
        staging_dir: Optional[str | os.PathLike[str]] = None,
        execution_profile: Optional[str] = None,
    ) -> list[str]:
        """Builds argv without shell interpolation for deterministic policy checks.

        Flowsh: when a ``flowsh_guard`` is configured the command is pre-flight
        checked (fail-closed). A tainted session always gets ``--unshare-net``
        (when bubblewrap is available), even if the caller requested network.
        ``staging_dir`` (or the constructor default) adds a staging bind mount.
        Write-capable profiles (``builder``/``untrusted_write``) mandate the OS
        sandbox on Linux and fail closed when bubblewrap is unavailable.
        """
        if not argv or any(not isinstance(arg, str) or "\x00" in arg for arg in argv):
            raise ValueError("Sandbox commands must be a non-empty sequence of valid strings.")
        root = Path(workspace).expanduser().resolve() if workspace is not None else self.workspace
        if root != self.workspace:
            raise PermissionError("Commands are restricted to the configured mission workspace.")

        self._flowsh_preflight(argv, root, propagate=False)
        effective_profile = normalize_execution_profile(execution_profile) or self.execution_profile
        effective_require_os_sandbox = bool(self.require_os_sandbox) or (
            effective_profile in WRITE_CAPABLE_PROFILES
        )
        requested_network = bool(allow_network) or bool(network)
        tainted = self.session_is_tainted
        network_allowed = requested_network and not tainted
        staging_path = (
            Path(staging_dir).expanduser().resolve()
            if staging_dir is not None
            else self.staging_dir
        )
        has_bwrap = bool(self.platform.startswith("linux") and self.bwrap_path)
        if requested_network and tainted and not has_bwrap:
            raise PermissionError(
                "Tainted sessions cannot request network access without OS network isolation."
            )
        # Diagnostic read-only bypass (Linux, no bubblewrap, sandbox not
        # required) may only run non-mutating, non-network commands. Any
        # network request here would silently execute on the host network
        # namespace, so it is rejected fail-closed.
        sandbox_bypassed = (
            self.platform.startswith("linux")
            and not self.bwrap_path
            and not effective_require_os_sandbox
        )
        if sandbox_bypassed and requested_network:
            raise PermissionError(
                "Diagnostic read-only execution cannot request network access "
                "without OS sandboxing; install bubblewrap (bwrap) or use a "
                "sandboxed execution profile."
            )
        metadata: dict[str, Any] = {
            "network_requested": requested_network,
            "network_allowed": network_allowed,
            "network_isolated": False,
            "session_taint": self.session_taint.to_dict(),
            "staging_dir": str(staging_path) if staging_path is not None else "",
            "overlay_staging": staging_path is not None,
            "flowsh_guard": self.flowsh_guard is not None,
            "execution_profile": effective_profile or "",
            "require_os_sandbox": effective_require_os_sandbox,
            "diagnostic_readonly_mode": bool(self.diagnostic_readonly_mode),
            "sandbox_bypassed": sandbox_bypassed,
        }

        if self.platform.startswith("linux") and self.bwrap_path:
            metadata["network_isolated"] = not network_allowed
            command = [self.bwrap_path]
            if not network_allowed:
                command.append("--unshare-net")
            command.extend(
                [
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
            )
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
                ]
            )
            if staging_path is not None:
                command.extend(["--bind", str(staging_path), str(staging_path)])
            command.extend(
                [
                    "--ro-bind-try", "/dev/null", str(root / ".env"),
                    "--chdir", str(root),
                    "--",
                    *argv,
                ]
            )
            self._last_command_metadata = dict(metadata)
            return command

        if effective_require_os_sandbox and self.platform.startswith("linux"):
            raise RuntimeError("OS sandboxing was required, but bubblewrap (bwrap) is unavailable.")
        self._last_command_metadata = dict(metadata)
        return list(argv)

    def run(
        self,
        argv: Sequence[str],
        *,
        timeout: Optional[float] = None,
        extra_environment: Optional[Mapping[str, str]] = None,
        allow_network: bool = False,
        network: Optional[bool] = None,
        staging_dir: Optional[str | os.PathLike[str]] = None,
        execution_profile: Optional[str] = None,
        **kwargs,
    ) -> subprocess.CompletedProcess:
        """Runs an argv-only command with workspace cwd and a sanitized environment."""
        if "shell" in kwargs or "cwd" in kwargs or "env" in kwargs:
            raise ValueError("Shell, cwd, and env overrides are controlled by ExecutionSandbox.")
        command = self.build_command(
            argv,
            allow_network=allow_network,
            network=network,
            staging_dir=staging_dir,
            execution_profile=execution_profile,
        )
        if self.flowsh_guard is not None:
            self._flowsh_preflight(argv, self.workspace, propagate=True)
        return subprocess.run(
            command,
            cwd=str(self.workspace),
            env=self.build_environment(extra_environment),
            timeout=timeout,
            shell=False,
            **kwargs,
        )
