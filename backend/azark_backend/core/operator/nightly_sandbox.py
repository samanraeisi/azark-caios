"""
AZARK OS — Autonomous Nightly Sandbox Controller (RHEL Stability Standard).
Provides deterministic branch isolation, thermal circuit breaking, offline
verification gating (py_compile + optional ruff + pytest), atomic commits,
guaranteed atomic rollback on test failure, and Phase 4 hardened Docker
sandbox execution (fail-closed, zero host-shell fallback).
"""

from __future__ import annotations

import logging
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

from pydantic import BaseModel, Field

from core.agents.sandbox.hardening import (
    DEFAULT_GRANT_SECRET,
    DEFAULT_NETWORK_MODE,
    DEFAULT_SANDBOX_USER,
    NetworkEgressGrant,
    ResourceLimits,
    SandboxPolicyError,
    SandboxProfile,
    SandboxRuntimeGate,
    SandboxUnavailableError,
    WorkspaceMountGuard,
    build_hardened_docker_args,
    get_hardened_sandbox_status,
)

logger = logging.getLogger("AZARK.Operator.NightlySandbox")

DEFAULT_SANDBOX_IMAGE = "azark-opencode-sandbox:v2.2.6"
ContainerRunner = Callable[[List[str], int], subprocess.CompletedProcess]


def _default_container_runner(cmd: List[str], timeout: int) -> subprocess.CompletedProcess:
    """Execute a hardened docker CLI command with shell=False (never host shell)."""
    return subprocess.run(
        cmd,
        shell=False,
        capture_output=True,
        text=True,
        timeout=timeout,
    )


class NightlyCycleReport(BaseModel):
    branch: str
    status: str  # committed | rolled_back | blocked
    reason: str
    commit_sha: Optional[str] = None
    gpu_temp_c: Optional[float] = None
    verification_passed: bool = False
    verification_output: str = ""
    lesson_recorded: str = ""
    changed_files: List[str] = Field(default_factory=list)


class AutonomousNightlyController:
    """Enforces Test-Gated Commit, Atomic Rollback & Phase 4 Hardened Sandbox Execution."""

    def __init__(
        self,
        repo_root: str | Path,
        allowed_branch_prefixes: Tuple[str, ...] = ("azark/nightly-", "azark/bench-"),
        max_gpu_temp_c: float = 82.0,
        python_executable: Optional[str] = None,
        *,
        sandbox_profile: SandboxProfile = SandboxProfile.STRICT,
        resource_limits: Optional[ResourceLimits] = None,
        network_mode: str = DEFAULT_NETWORK_MODE,
        container_image: str = DEFAULT_SANDBOX_IMAGE,
        docker_bin: Optional[str] = None,
        container_runner: Optional[ContainerRunner] = None,
        require_container_verification: bool = False,
    ):
        self.repo_root = Path(repo_root).resolve()
        self.allowed_branch_prefixes = allowed_branch_prefixes
        self.max_gpu_temp_c = max_gpu_temp_c
        self.python_executable = python_executable or sys.executable
        self.sandbox_profile = sandbox_profile
        self.resource_limits = resource_limits or ResourceLimits()
        self.network_mode = network_mode
        self.container_image = container_image
        self.docker_bin = docker_bin
        self.container_runner: ContainerRunner = container_runner or _default_container_runner
        self.require_container_verification = require_container_verification
        self.mount_guard = WorkspaceMountGuard(self.repo_root)
        self.runtime_gate = SandboxRuntimeGate(docker_bin=self.docker_bin)

    def sandbox_status(self) -> Dict[str, Any]:
        """Return canonical Phase 4 hardened sandbox posture for this controller."""
        status = get_hardened_sandbox_status(docker_bin=self.docker_bin)
        status["sandbox_profile"] = self.sandbox_profile.value
        status["network_mode"] = self.network_mode
        status["container_image"] = self.container_image
        status["require_container_verification"] = self.require_container_verification
        return status

    def _validate_workspace_paths(self, paths: List[str], *, strip_pytest_node: bool = False) -> List[Path]:
        """Validate every path against WorkspaceMountGuard (blocks traversal, sensitive, symlink escape)."""
        validated: List[Path] = []
        for raw in paths:
            file_part = raw.split("::", 1)[0] if strip_pytest_node else raw
            if not file_part:
                raise SandboxPolicyError("Empty path is not permitted in sandbox verification.")
            candidate = Path(file_part)
            target = candidate if candidate.is_absolute() else (self.repo_root / candidate)
            validated.append(self.mount_guard.validate(target))
        return validated

    def prepare_hardened_docker_command(
        self,
        command_args: List[str],
        *,
        mount_path: Optional[str | Path] = None,
        container_mount: str = "/workspace",
        mount_mode: Optional[str] = None,
        image: Optional[str] = None,
        sandbox_profile: Optional[SandboxProfile] = None,
        resource_limits: Optional[ResourceLimits] = None,
        network_mode: Optional[str] = None,
        network_grant: Optional[NetworkEgressGrant] = None,
        grant_secret: str = DEFAULT_GRANT_SECRET,
        env_vars: Optional[Dict[str, str]] = None,
        user_uid_gid: str = DEFAULT_SANDBOX_USER,
        container_name: Optional[str] = None,
        labels: Optional[Dict[str, str]] = None,
    ) -> List[str]:
        """Validate mount/profile policy and build hardened ``docker create`` args."""
        if not command_args:
            raise SandboxPolicyError("Hardened sandbox requires a non-empty command_args list.")

        effective_profile = sandbox_profile or self.sandbox_profile
        effective_limits = resource_limits or self.resource_limits
        effective_network = self.network_mode if network_mode is None else network_mode

        target_mount = self.repo_root if mount_path is None else mount_path
        validated_mount = self.mount_guard.validate(target_mount)

        default_mode = "rw" if effective_profile == SandboxProfile.WORKSPACE_RW else "ro"
        effective_mode = default_mode if mount_mode is None else mount_mode
        if effective_mode not in ("ro", "rw"):
            raise SandboxPolicyError(f"Unsupported workspace mount mode '{effective_mode}'.")
        if effective_mode == "rw" and effective_profile != SandboxProfile.WORKSPACE_RW:
            raise SandboxPolicyError(
                f"Mount mode 'rw' is forbidden under sandbox profile '{effective_profile.value}'."
            )

        merged_labels = {
            "azark.managed": "true",
            "azark.subsystem": "nightly_sandbox",
            "azark.profile": effective_profile.value,
        }
        if labels:
            merged_labels.update(labels)

        return build_hardened_docker_args(
            docker_bin=self.docker_bin,
            image=image or self.container_image,
            command_args=list(command_args),
            resource_limits=effective_limits,
            sandbox_profile=effective_profile,
            network_mode=effective_network,
            network_grant=network_grant,
            grant_secret=grant_secret,
            env_vars=env_vars,
            workspace_mount=(str(validated_mount), container_mount, effective_mode),
            user_uid_gid=user_uid_gid,
            container_name=container_name,
            labels=merged_labels,
        )

    def run_in_hardened_sandbox(
        self,
        command_args: List[str],
        *,
        mount_path: Optional[str | Path] = None,
        container_mount: str = "/workspace",
        mount_mode: Optional[str] = None,
        image: Optional[str] = None,
        sandbox_profile: Optional[SandboxProfile] = None,
        resource_limits: Optional[ResourceLimits] = None,
        network_mode: Optional[str] = None,
        network_grant: Optional[NetworkEgressGrant] = None,
        grant_secret: str = DEFAULT_GRANT_SECRET,
        env_vars: Optional[Dict[str, str]] = None,
        user_uid_gid: str = DEFAULT_SANDBOX_USER,
        container_name: Optional[str] = None,
        labels: Optional[Dict[str, str]] = None,
        timeout_sec: Optional[int] = None,
    ) -> subprocess.CompletedProcess:
        """Execute a command inside a hardened Docker container (fail-closed).

        Validates mounts via WorkspaceMountGuard, enforces container runtime
        availability via SandboxRuntimeGate, and builds hardened Docker flags.
        Never falls back to an unsandboxed host shell.
        """
        effective_limits = resource_limits or self.resource_limits
        effective_timeout = timeout_sec if timeout_sec is not None else effective_limits.timeout_seconds

        create_cmd = self.prepare_hardened_docker_command(
            command_args,
            mount_path=mount_path,
            container_mount=container_mount,
            mount_mode=mount_mode,
            image=image,
            sandbox_profile=sandbox_profile,
            resource_limits=effective_limits,
            network_mode=network_mode,
            network_grant=network_grant,
            grant_secret=grant_secret,
            env_vars=env_vars,
            user_uid_gid=user_uid_gid,
            container_name=container_name,
            labels=labels,
        )

        # Fail-closed: refuse host execution when Docker is unavailable.
        self.runtime_gate.enforce(requires_container=True)

        docker_bin = create_cmd[0]
        create_res = self.container_runner(create_cmd, effective_timeout)
        if create_res.returncode != 0:
            return create_res

        container_id = (create_res.stdout or "").strip()
        if not container_id:
            raise SandboxPolicyError("Docker create returned an empty container id; fail-closed.")

        try:
            return self.container_runner([docker_bin, "start", "-a", container_id], effective_timeout)
        finally:
            try:
                self.container_runner([docker_bin, "rm", "-f", container_id], 10)
            except Exception as exc:
                logger.warning("Failed removing sandbox container %s: %s", container_id[:12], exc)

    def _run_git(self, *args: str, timeout: float = 15.0) -> subprocess.CompletedProcess:
        return subprocess.run(
            ["git", "-C", str(self.repo_root), *args],
            capture_output=True,
            text=True,
            timeout=timeout,
        )

    def get_active_branch(self) -> str:
        res = self._run_git("rev-parse", "--abbrev-ref", "HEAD", timeout=3.0)
        return res.stdout.strip() if res.returncode == 0 else ""

    def is_isolated_branch(self, branch: Optional[str] = None) -> bool:
        b = branch if branch is not None else self.get_active_branch()
        if not b or b in ("main", "master", "HEAD"):
            return False
        return any(b.startswith(prefix) for prefix in self.allowed_branch_prefixes)

    @staticmethod
    def read_gpu_temp_c() -> Optional[float]:
        try:
            res = subprocess.run(
                ["nvidia-smi", "--query-gpu=temperature.gpu", "--format=csv,noheader,nounits"],
                capture_output=True,
                text=True,
                timeout=2.0,
            )
            if res.returncode == 0 and res.stdout.strip():
                return float(res.stdout.strip().splitlines()[0].strip())
        except Exception:
            pass
        return None

    def run_verification_gate(
        self,
        changed_files: List[str],
        pytest_targets: List[str],
        timeout_sec: int = 120,
        *,
        require_container: Optional[bool] = None,
        env_vars: Optional[Dict[str, str]] = None,
        network_grant: Optional[NetworkEgressGrant] = None,
        grant_secret: str = DEFAULT_GRANT_SECRET,
    ) -> Tuple[bool, str]:
        """Runs 100% offline verification: py_compile -> optional ruff -> pytest.

        Always validates paths via WorkspaceMountGuard (blocking traversal,
        sensitive host paths, and symlink escapes). When ``require_container``
        (or ``self.require_container_verification``) is True, executes every
        verification step inside the hardened Docker sandbox and fails closed
        with ``SandboxUnavailableError`` / ``SandboxPolicyError`` if isolation
        requirements cannot be met.
        """
        validated_changed = self._validate_workspace_paths(changed_files, strip_pytest_node=False)
        validated_targets = self._validate_workspace_paths(pytest_targets, strip_pytest_node=True)

        use_container = (
            self.require_container_verification if require_container is None else require_container
        )

        logs: List[str] = []
        if use_container:
            container_mount = "/workspace"
            py_container_files = [
                f"{container_mount}/{p.relative_to(self.repo_root).as_posix()}"
                for p in validated_changed
                if str(p).endswith(".py") and p.exists()
            ]
            # Fail-closed even if no files exist when container verification is demanded.
            self.runtime_gate.enforce(requires_container=True)
            if py_container_files:
                comp = self.run_in_hardened_sandbox(
                    ["python3", "-m", "py_compile", *py_container_files],
                    container_mount=container_mount,
                    env_vars=env_vars,
                    network_grant=network_grant,
                    grant_secret=grant_secret,
                    timeout_sec=min(timeout_sec, self.resource_limits.timeout_seconds),
                )
                if comp.returncode != 0:
                    logs.append(f"[FAIL] py_compile:\n{comp.stderr or comp.stdout}")
                    return False, "\n".join(logs)
                logs.append(f"[PASS] py_compile ({len(py_container_files)} file(s))")

            if pytest_targets:
                container_targets: List[str] = []
                for raw, resolved in zip(pytest_targets, validated_targets):
                    rel_posix = resolved.relative_to(self.repo_root).as_posix()
                    node_suffix = f"::{raw.split('::', 1)[1]}" if "::" in raw else ""
                    container_targets.append(f"{container_mount}/{rel_posix}{node_suffix}")
                pt = self.run_in_hardened_sandbox(
                    [
                        "python3",
                        "-m",
                        "pytest",
                        "-q",
                        "--tb=short",
                        "-W",
                        "ignore::DeprecationWarning",
                        "-o",
                        "cache_dir=/tmp/.pytest_cache",
                        *container_targets,
                    ],
                    container_mount=container_mount,
                    env_vars=env_vars,
                    network_grant=network_grant,
                    grant_secret=grant_secret,
                    timeout_sec=min(timeout_sec, self.resource_limits.timeout_seconds),
                )
                summary = ((pt.stdout or "") + "\n" + (pt.stderr or "")).strip()
                if pt.returncode != 0:
                    logs.append(f"[FAIL] pytest:\n{summary[-800:]}")
                    return False, "\n".join(logs)
                logs.append(f"[PASS] pytest: {summary.splitlines()[-1] if summary else 'ok'}")

            return True, "\n".join(logs)

        py_files = [
            str(p)
            for p in validated_changed
            if str(p).endswith(".py") and p.exists()
        ]

        if py_files:
            comp = subprocess.run(
                [self.python_executable, "-m", "py_compile", *py_files],
                capture_output=True,
                text=True,
                timeout=30,
            )
            if comp.returncode != 0:
                logs.append(f"[FAIL] py_compile:\n{comp.stderr or comp.stdout}")
                return False, "\n".join(logs)
            logs.append(f"[PASS] py_compile ({len(py_files)} file(s))")

            venv_ruff = Path(self.python_executable).absolute().parent / "ruff"
            ruff_bin = str(venv_ruff) if venv_ruff.exists() else shutil.which("ruff")
            if ruff_bin:
                rf = subprocess.run(
                    [ruff_bin, "check", "--select", "E9,F63,F7,F82", *py_files],
                    capture_output=True,
                    text=True,
                    timeout=30,
                )
                if rf.returncode != 0:
                    logs.append(f"[FAIL] ruff:\n{rf.stdout}\n{rf.stderr}")
                    return False, "\n".join(logs)
                logs.append("[PASS] ruff fatal lint check")

        if pytest_targets:
            pt = subprocess.run(
                [self.python_executable, "-m", "pytest", "-q", "--tb=short", "-W", "ignore::DeprecationWarning", *pytest_targets],
                cwd=str(self.repo_root),
                capture_output=True,
                text=True,
                timeout=timeout_sec,
            )
            summary = (pt.stdout + "\n" + pt.stderr).strip()
            if pt.returncode != 0:
                logs.append(f"[FAIL] pytest:\n{summary[-800:]}")
                return False, "\n".join(logs)
            logs.append(f"[PASS] pytest: {summary.splitlines()[-1] if summary else 'ok'}")

        return True, "\n".join(logs)

    def atomic_rollback(
        self,
        tracked_files: List[str],
        untracked_files: Optional[List[str]] = None,
    ) -> bool:
        """Restores tracked files via git checkout and removes specified untracked sandbox files."""
        ok = True
        if tracked_files:
            res = self._run_git("checkout", "--", *tracked_files, timeout=10.0)
            if res.returncode != 0:
                logger.error("Atomic rollback git checkout failed: %s", res.stderr)
                ok = False
        for uf in (untracked_files or []):
            target = (self.repo_root / uf).resolve()
            if target.is_relative_to(self.repo_root) and target.exists() and target.is_file():
                try:
                    target.unlink()
                except Exception as exc:
                    logger.error("Failed removing untracked file %s: %s", target, exc)
                    ok = False
        return ok

    def finalize_cycle(
        self,
        changed_files: List[str],
        pytest_targets: List[str],
        commit_message: str,
        untracked_files: Optional[List[str]] = None,
        gpu_temp_override_c: Optional[float] = None,
    ) -> NightlyCycleReport:
        branch = self.get_active_branch()
        temp_c = (
            float(gpu_temp_override_c)
            if gpu_temp_override_c is not None
            else self.read_gpu_temp_c()
        )

        if not self.is_isolated_branch(branch):
            return NightlyCycleReport(
                branch=branch,
                status="blocked",
                reason=f"Refused autonomous commit on non-isolated branch '{branch}'.",
                gpu_temp_c=temp_c,
                changed_files=list(changed_files),
            )

        if temp_c is not None and temp_c >= self.max_gpu_temp_c:
            self.atomic_rollback(changed_files, untracked_files=untracked_files)
            return NightlyCycleReport(
                branch=branch,
                status="blocked",
                reason=f"Thermal guard tripped ({temp_c:.1f}C >= {self.max_gpu_temp_c:.1f}C); rolled back safely.",
                gpu_temp_c=temp_c,
                changed_files=list(changed_files),
            )

        passed, output = self.run_verification_gate(changed_files, pytest_targets)
        if not passed:
            self.atomic_rollback(changed_files, untracked_files=untracked_files)
            lesson = (
                f"Autonomous patch on branch '{branch}' touching {changed_files} failed verification "
                f"and was atomically rolled back. Evidence: {output.splitlines()[-1] if output else 'unknown'}"
            )
            return NightlyCycleReport(
                branch=branch,
                status="rolled_back",
                reason="Verification gate failed; changes rolled back atomically.",
                gpu_temp_c=temp_c,
                verification_passed=False,
                verification_output=output,
                lesson_recorded=lesson,
                changed_files=list(changed_files),
            )

        add_res = self._run_git("add", *changed_files)
        if add_res.returncode != 0:
            self.atomic_rollback(changed_files, untracked_files=untracked_files)
            return NightlyCycleReport(
                branch=branch,
                status="rolled_back",
                reason=f"git add failed: {add_res.stderr.strip()}",
                gpu_temp_c=temp_c,
                verification_passed=True,
                verification_output=output,
                changed_files=list(changed_files),
            )

        commit_res = self._run_git("commit", "-m", commit_message)
        if commit_res.returncode != 0:
            self.atomic_rollback(changed_files, untracked_files=untracked_files)
            return NightlyCycleReport(
                branch=branch,
                status="rolled_back",
                reason=f"git commit failed: {commit_res.stderr.strip()}",
                gpu_temp_c=temp_c,
                verification_passed=True,
                verification_output=output,
                changed_files=list(changed_files),
            )

        sha = self._run_git("rev-parse", "--short", "HEAD").stdout.strip()
        return NightlyCycleReport(
            branch=branch,
            status="committed",
            reason="Verification gate passed; committed atomically to isolated sandbox branch.",
            commit_sha=sha,
            gpu_temp_c=temp_c,
            verification_passed=True,
            verification_output=output,
            lesson_recorded=f"Verified autonomous improvement committed ({sha}) on {branch}.",
            changed_files=list(changed_files),
        )
