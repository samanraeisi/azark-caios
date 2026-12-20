"""
AZARK OS — Docker Sandbox Execution Backend (AG-03).
Launches external coding agents in disposable, hardened Docker containers.
Enforces non-root, read-only rootfs, dropped capabilities, no-new-privileges,
and strict network isolation (Fail-Closed).
"""

import asyncio
import json
import logging
import os
import shutil
from pathlib import Path
from typing import Any, Dict, List, Optional
from uuid import uuid4

from core.agents.sandbox.models import (
    SandboxAccessMode,
    SandboxPolicy,
    SandboxProcessHandle,
)
from core.agents.sandbox.hardening import (
    DEFAULT_GRANT_SECRET,
    NetworkEgressGrant,
    ResourceLimits,
    SandboxProfile,
    SandboxRuntimeGate,
    WorkspaceMountGuard,
    build_hardened_docker_args,
)
from core.security.sandbox_readiness import (
    SandboxReadinessChecker,
    SandboxState,
)

logger = logging.getLogger("AZARK.Agent.Sandbox.Docker")

FORBIDDEN_SANDBOX_ENV_SUBSTRINGS = (
    "OPENAI_",
    "ANTHROPIC_",
    "GEMINI_",
    "GOOGLE_API_KEY",
    "OPENROUTER_",
    "COHERE_",
    "MISTRAL_",
    "OLLAMA",
    "LLAMA_CPP",
    "VLLM_",
    "POSTGRES",
    "DATABASE_URL",
    "NEO4J",
    "QDRANT",
    "REDIS_",
    "AWS_SECRET",
)

FORBIDDEN_LLM_ENDPOINTS = (
    "api.openai.com",
    "api.anthropic.com",
    "generativelanguage.googleapis.com",
    "openrouter.ai",
    "11434",
    "ollama",
    "llama.cpp",
)


def sanitize_sandbox_env(env_vars: Dict[str, str]) -> Dict[str, str]:
    """
    Fail-closed filter ensuring external specialist agent sandboxes cannot receive
    hosted LLM keys, second local inference engine URLs (Ollama/llama.cpp), or
    direct database credentials.
    """
    cleaned: Dict[str, str] = {}
    for k, v in (env_vars or {}).items():
        key_upper = str(k).upper()
        val_lower = str(v).lower()
        if any(bad in key_upper for bad in FORBIDDEN_SANDBOX_ENV_SUBSTRINGS):
            raise PermissionError(
                f"SANDBOX SECURITY BLOCK: Forbidden environment variable '{k}' cannot be exposed to an agent sandbox."
            )
        if any(ep in val_lower for ep in FORBIDDEN_LLM_ENDPOINTS):
            raise PermissionError(
                f"SANDBOX SECURITY BLOCK: Environment variable '{k}' references a forbidden hosted or secondary LLM endpoint."
            )
        cleaned[str(k)] = str(v)

    # Pin AirLLM-only gateway policy inside every launched container
    cleaned["AZARK_LLM_GATEWAY_POLICY"] = "airllm_only"
    cleaned["AZARK_DIRECT_DB_ACCESS"] = "denied"
    return cleaned



class DockerProcessHandle(SandboxProcessHandle):
    """Wraps container execution process and coordinates cleanup on host."""

    def __init__(self, process: asyncio.subprocess.Process, container_id: str, docker_bin: str):
        self._process = process
        self.container_id = container_id
        self._docker_bin = docker_bin
        self._is_cleaned_up = False

    @property
    def stdin(self) -> Any:
        return self._process.stdin

    @property
    def stdout(self) -> Any:
        return self._process.stdout

    @property
    def stderr(self) -> Any:
        return self._process.stderr

    @property
    def returncode(self) -> Optional[int]:
        return self._process.returncode

    async def wait(self) -> int:
        code = await self._process.wait()
        await self.cleanup()
        return code

    def terminate(self) -> None:
        if self._process.returncode is None:
            try:
                self._process.terminate()
            except ProcessLookupError:
                pass
        # Asynchronously stop container
        asyncio.create_task(self._docker_stop())

    def kill(self) -> None:
        if self._process.returncode is None:
            try:
                self._process.kill()
            except ProcessLookupError:
                pass
        asyncio.create_task(self._docker_rm_force())

    async def _docker_stop(self) -> None:
        try:
            stop_proc = await asyncio.create_subprocess_exec(
                self._docker_bin, "stop", "-t", "2", self.container_id,
                stdout=asyncio.subprocess.DEVNULL,
                stderr=asyncio.subprocess.DEVNULL,
            )
            await stop_proc.wait()
        except Exception:
            pass
        await self.cleanup()

    async def _docker_rm_force(self) -> None:
        try:
            rm_proc = await asyncio.create_subprocess_exec(
                self._docker_bin, "rm", "-f", self.container_id,
                stdout=asyncio.subprocess.DEVNULL,
                stderr=asyncio.subprocess.DEVNULL,
            )
            await rm_proc.wait()
        except Exception:
            pass

    async def cleanup(self) -> None:
        if self._is_cleaned_up:
            return
        self._is_cleaned_up = True
        try:
            rm_proc = await asyncio.create_subprocess_exec(
                self._docker_bin, "rm", "-f", self.container_id,
                stdout=asyncio.subprocess.DEVNULL,
                stderr=asyncio.subprocess.DEVNULL,
            )
            await rm_proc.wait()
        except Exception as exc:
            logger.warning(f"Error during container {self.container_id[:12]} removal: {exc}")


class DockerSandboxBackend:
    """
    Backend launcher implementing OS-level container isolation for OpenCode ACP.
    """

    def __init__(
        self,
        docker_bin: Optional[str] = None,
        readiness_checker: Optional[Any] = None,
    ):
        self.docker_bin = docker_bin or shutil.which("docker") or "/usr/bin/docker"
        self.checker = readiness_checker or SandboxReadinessChecker

    def validate_workspace_path(self, workspace_path: Path) -> Path:
        canonical_path = workspace_path.resolve()
        if not canonical_path.exists() or not canonical_path.is_dir():
            raise ValueError(f"Workspace path does not exist or is not a directory: {canonical_path}")
        return canonical_path

    async def launch(
        self,
        policy: SandboxPolicy,
        command_args: Optional[List[str]] = None,
        *,
        hardened: bool = False,
        resource_limits: Optional[ResourceLimits] = None,
        network_grant: Optional[NetworkEgressGrant] = None,
        sandbox_profile: Optional[SandboxProfile] = None,
        grant_secret: str = DEFAULT_GRANT_SECRET,
    ) -> DockerProcessHandle:
        """
        Creates, verifies, and executes a containerized agent session.
        Enforces Fail-Closed check before spawning container.

        When ``hardened=True`` the Phase 4 execution guard is applied:
        fail-closed runtime availability, workspace mount containment, and a
        deterministic fully-hardened Docker argument list. The default
        (hardened=False) preserves the legacy AG-03 code path unchanged.
        """
        # 0. Phase 4 fail-closed execution guard (hardened path only).
        if hardened:
            SandboxRuntimeGate(docker_bin=self.docker_bin).enforce(requires_container=True)
            WorkspaceMountGuard(policy.workspace_dir).validate(policy.workspace_dir)

        # 1. Enforce live readiness check
        report = self.checker.check_readiness(policy.image_name)
        if report.state != SandboxState.READY:
            err = (
                f"SECURITY BLOCK: Cannot launch sandboxed session '{policy.session_id}'. "
                f"Sandbox is in state {report.state.value}. Missing: {report.missing_capabilities}"
            )
            logger.error(err)
            raise PermissionError(err)

        # 2. Validate workspace containment
        canonical_workspace = self.validate_workspace_path(policy.workspace_dir)

        # Phase 3: Pin container creation to verified immutable image ID if verified
        target_image = report.image_id if (report.image_verified and report.image_id) else policy.image_name

        # 3. Construct docker create command
        mount_mode = "ro" if policy.access_mode == SandboxAccessMode.READ_ONLY else "rw"
        container_name = f"azark-agent-{policy.session_id[:16]}-{uuid4().hex[:6]}"

        if hardened:
            create_cmd = build_hardened_docker_args(
                docker_bin=self.docker_bin,
                image=target_image,
                command_args=command_args,
                resource_limits=resource_limits,
                network_grant=network_grant,
                grant_secret=grant_secret,
                env_vars=policy.env_vars,
                workspace_mount=(
                    str(canonical_workspace),
                    policy.container_workspace_mount,
                    mount_mode,
                ),
                user_uid_gid=policy.user,
                container_name=container_name,
                labels=policy.labels,
            )
        else:
            create_cmd = [
                self.docker_bin, "create",
                "-i",
                "--name", container_name,
                "--user", policy.user,
                "--pids-limit", str(policy.pids_limit),
                "--memory", policy.memory_limit,
                "--cpus", str(policy.cpu_limit),
                "--shm-size", policy.shm_size,
                "-v", f"{canonical_workspace}:{policy.container_workspace_mount}:{mount_mode}",
                # Mount ephemeral writable tmpfs for unprivileged agent home/cache
                "--tmpfs", "/home/agent:rw,noexec,nosuid,size=128m,uid=1000,gid=1000,mode=1777",
                "--tmpfs", "/tmp:rw,noexec,nosuid,size=64m,uid=1000,gid=1000,mode=1777",
            ]

            target_net = "bridge" if policy.network_enabled and policy.network_mode == "none" else policy.network_mode
            if not policy.network_enabled and policy.network_mode == "none":
                target_net = "none"
            create_cmd.extend(["--network", target_net])

            safe_env = sanitize_sandbox_env(policy.env_vars)
            for env_k, env_v in safe_env.items():
                create_cmd.extend(["-e", f"{env_k}={env_v}"])

            if policy.read_only_root:
                create_cmd.append("--read-only")

            if policy.drop_all_caps:
                create_cmd.append("--cap-drop=ALL")

            if policy.no_new_privileges:
                create_cmd.append("--security-opt=no-new-privileges:true")

            for k, v in policy.labels.items():
                create_cmd.extend(["--label", f"{k}={v}"])
            create_cmd.extend(["--label", f"azark.session_id={policy.session_id}"])

            create_cmd.append(target_image)
            if command_args:
                create_cmd.extend(command_args)

        # 4. Create container
        create_proc = await asyncio.create_subprocess_exec(
            *create_cmd,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        stdout_c, stderr_c = await create_proc.communicate()
        if create_proc.returncode != 0:
            err_msg = stderr_c.decode("utf-8", errors="replace").strip()
            raise RuntimeError(f"Failed to create sandbox container: {err_msg}")

        container_id = stdout_c.decode("utf-8", errors="replace").strip()

        # 5. Inspect container configuration before execution (Runtime Verification)
        try:
            inspect_proc = await asyncio.create_subprocess_exec(
                self.docker_bin, "inspect", container_id,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
            out_i, _ = await inspect_proc.communicate()
            inspect_data = json.loads(out_i.decode("utf-8"))[0]

            host_cfg = inspect_data.get("HostConfig", {})
            cfg = inspect_data.get("Config", {})

            # Assert security invariants
            user_val = str(cfg.get("User", "")).strip().lower()
            if not user_val or user_val in ("root", "0", "0:0"):
                raise SecurityError(f"Security violation: Container configured with root or empty user '{user_val}'!")

            if not host_cfg.get("ReadonlyRootfs"):
                raise SecurityError("Container Rootfs is not read-only!")
            if host_cfg.get("NetworkMode") != "none" and not policy.network_enabled and policy.network_mode == "none":
                raise SecurityError("Network isolation breached: NetworkMode is not none!")
            if host_cfg.get("Privileged"):
                raise SecurityError("Container launched with privileged mode enabled!")

            # Verify no unauthorized host volume mounts
            mounts = inspect_data.get("Mounts", [])
            for m in mounts:
                dst = m.get("Destination")
                if dst == policy.container_workspace_mount:
                    if policy.access_mode == SandboxAccessMode.READ_ONLY and m.get("RW") is not False:
                        raise SecurityError("Workspace mount violates READ_ONLY policy!")
                elif not m.get("Type") == "tmpfs":
                    # Disallow any non-tmpfs external mount
                    raise SecurityError(f"Unauthorized persistent volume detected: {dst}")

        except Exception as exc:
            # Self-healing teardown on security breach
            await asyncio.create_subprocess_exec(self.docker_bin, "rm", "-f", container_id)
            raise SecurityError(f"Container runtime inspection failed: {exc}") from exc

        # 6. Start container with attached stdio streams
        start_cmd = [self.docker_bin, "start", "-a", "-i", container_id]
        run_proc = await asyncio.create_subprocess_exec(
            *start_cmd,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )

        return DockerProcessHandle(run_proc, container_id, self.docker_bin)


class SecurityError(PermissionError):
    """Raised when container execution boundaries are breached or invalidated."""
    pass
