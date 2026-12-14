"""
Core Security Layer: Real Sandbox Readiness & Isolation Verification (AG-03).
Enforces strict live inspections of Docker daemon connectivity, image presence,
and kernel security capabilities before authorizing external agent execution.
"""

import json
import logging
import os
import shutil
import subprocess
from enum import Enum
from typing import Any, Dict, List, Optional
from pydantic import BaseModel, Field

logger = logging.getLogger("AZARK.Security.SandboxReadiness")


class SandboxState(str, Enum):
    """Structured operational readiness states for AG-03 OS sandbox."""
    UNAVAILABLE = "UNAVAILABLE"
    CONFIGURED = "CONFIGURED"
    READY = "READY"
    DEGRADED = "DEGRADED"
    FAILED = "FAILED"


class SandboxReadinessReport(BaseModel):
    """Detailed evidence ledger confirming or rejecting OS-level isolation."""
    state: SandboxState
    docker_available: bool = False
    daemon_reachable: bool = False
    image_verified: bool = False
    image_id: Optional[str] = None
    supported_security_options: List[str] = Field(default_factory=list)
    missing_capabilities: List[str] = Field(default_factory=list)
    details: Dict[str, Any] = Field(default_factory=dict)


class SandboxReadinessChecker:
    """Live verification engine inspecting container isolation primitives."""

    DEFAULT_IMAGE: str = "azark-opencode-sandbox:v2.2.6"
    EXPECTED_IMAGE_ID: str = os.getenv(
        "AZARK_SANDBOX_IMAGE_ID",
        "sha256:8cbc69d5781cb7b2e2bcbf2741f63f7ac1bb976ca223afe2a3273b1214a0c31e",
    )

    @classmethod
    def check_readiness(cls, image_name: Optional[str] = None, expected_image_id: Optional[str] = None) -> SandboxReadinessReport:
        expected_id = expected_image_id or cls.EXPECTED_IMAGE_ID
        target_image = image_name or cls.DEFAULT_IMAGE
        report = SandboxReadinessReport(state=SandboxState.UNAVAILABLE)

        docker_bin = shutil.which("docker")
        if not docker_bin:
            report.missing_capabilities.append("docker_cli_missing")
            report.details["error"] = "Docker CLI is not installed or not in PATH."
            return report

        report.docker_available = True

        # Check Docker daemon connectivity
        try:
            ver_res = subprocess.run(
                [docker_bin, "version", "--format", "{{json .Server}}"],
                capture_output=True,
                text=True,
                timeout=5,
            )
            if ver_res.returncode != 0:
                report.state = SandboxState.UNAVAILABLE
                report.missing_capabilities.append("docker_daemon_unreachable")
                report.details["error"] = f"Docker daemon unreachable: {ver_res.stderr.strip()}"
                return report
            report.daemon_reachable = True
        except (subprocess.TimeoutExpired, Exception) as exc:
            report.state = SandboxState.FAILED
            report.missing_capabilities.append("docker_daemon_timeout")
            report.details["error"] = str(exc)
            return report

        # Inspect Docker Security Options (seccomp, cgroups)
        try:
            info_res = subprocess.run(
                [docker_bin, "info", "--format", "{{json .SecurityOptions}}"],
                capture_output=True,
                text=True,
                timeout=5,
            )
            if info_res.returncode == 0 and info_res.stdout.strip():
                try:
                    sec_opts = json.loads(info_res.stdout.strip())
                    if isinstance(sec_opts, list):
                        report.supported_security_options = sec_opts
                except json.JSONDecodeError:
                    report.supported_security_options = [info_res.stdout.strip()]
        except Exception as exc:
            logger.debug("Failed to inspect Docker security options: %s", exc)

        # Inspect local Sandbox Image
        try:
            img_res = subprocess.run(
                [docker_bin, "image", "inspect", target_image, "--format", "{{.Id}}"],
                capture_output=True,
                text=True,
                timeout=5,
            )
            if img_res.returncode == 0 and img_res.stdout.strip():
                actual_id = img_res.stdout.strip()
                report.image_id = actual_id
                if expected_id and actual_id != expected_id:
                    report.state = SandboxState.FAILED
                    report.missing_capabilities.append("image_identity_mismatch")
                    report.details["error"] = f"Image ID '{actual_id}' does not match expected immutable ID '{expected_id}'."
                    return report
                report.image_verified = True
            else:
                report.state = SandboxState.CONFIGURED
                report.missing_capabilities.append("sandbox_image_missing")
                report.details["error"] = f"Image '{target_image}' not found locally."
                return report
        except Exception as exc:
            report.state = SandboxState.FAILED
            report.details["error"] = f"Image inspection error: {exc}"
            return report

        # All checks passed: Mark as READY
        report.state = SandboxState.READY
        return report

    @classmethod
    def is_sandbox_ready(cls, image_name: Optional[str] = None) -> bool:
        """Backward-compatible boolean readiness check."""
        report = cls.check_readiness(image_name)
        return report.state == SandboxState.READY

    @classmethod
    def assert_sandbox_ready_for_execution(cls, image_name: Optional[str] = None) -> SandboxReadinessReport:
        """Enforces Fail-Closed security. Raises PermissionError if sandbox is not READY."""
        report = cls.check_readiness(image_name)
        if report.state != SandboxState.READY:
            err_msg = (
                f"SECURITY BLOCK: OS-level sandbox is not ready (State: {report.state.value}). "
                f"Missing: {', '.join(report.missing_capabilities) or 'None'}. "
                f"Details: {report.details.get('error', 'Execution denied under Fail-Closed policy.')}"
            )
            logger.error(err_msg)
            raise PermissionError(err_msg)
        return report
