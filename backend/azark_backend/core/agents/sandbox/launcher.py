"""
AZARK OS — Sandbox Process Launcher (AG-03).
Coordinates sandbox policy derivation, live readiness checks, and container launch.
Enforces strict Fail-Closed security: rejects execution if sandbox is unready.
"""

import logging
from pathlib import Path
from typing import Any, Dict, List, Optional
from uuid import uuid4

from core.agents.runtime_contract import AgentExecutionMode, AgentTask
from core.agents.sandbox.docker_backend import DockerSandboxBackend
from core.agents.sandbox.models import (
    SandboxAccessMode,
    SandboxPolicy,
    SandboxProcessHandle,
)
from core.security.egress import (
    NetworkAccessRequest,
    NetworkPolicyResolver,
    NetworkProfile,
)
from core.security.sandbox_readiness import (
    SandboxReadinessChecker,
    SandboxState,
)

logger = logging.getLogger("AZARK.Agent.Sandbox.Launcher")


class SandboxProcessLauncher:
    """
    Launch coordinator enforcing policy derivation and container isolation.
    """

    def __init__(
        self,
        backend: Optional[DockerSandboxBackend] = None,
        readiness_checker: Optional[Any] = None,
        default_image: str = "azark-opencode-sandbox:v2.2.6",
        security_registry: Optional[Any] = None,
    ):
        self.checker = readiness_checker or SandboxReadinessChecker
        self.backend = backend or DockerSandboxBackend(readiness_checker=self.checker)
        self.default_image = default_image
        self.security_registry = security_registry or getattr(self.backend, "security_registry", None)
        self.network_resolver = NetworkPolicyResolver()

    def derive_policy(
        self,
        task: AgentTask,
        session_id: str,
        workspace_path: Path,
    ) -> SandboxPolicy:
        """
        Derives an immutable SandboxPolicy from AgentTask and verified workspace.
        Enforces read-only mount unless authorized write context is presented.
        """
        if task.execution_mode == AgentExecutionMode.SANDBOX_WRITE:
            # AG-04: Authoritative registry check instead of metadata trust
            grant_id_raw = task.metadata.get("trusted_grant_id")
            access_mode = SandboxAccessMode.READ_ONLY

            if grant_id_raw:
                try:
                    from uuid import UUID
                    from core.security.execution_context import TrustedExecutionRegistry
                    # Check against injected or global registry
                    sec_reg = self.security_registry or getattr(self.backend, "security_registry", None)
                    if sec_reg:
                        grant = sec_reg.get_grant(UUID(str(grant_id_raw)))
                    else:
                        grant = None
                    if grant and not grant.is_consumed and grant.task_id == str(task.task_id):
                        access_mode = SandboxAccessMode.READ_WRITE
                    else:
                        logger.warning(f"SANDBOX SECURITY: Invalid/expired grant '{grant_id_raw}' for task '{task.task_id}'. Demoting to READ_ONLY.")
                except Exception as exc:
                    logger.warning(f"SANDBOX SECURITY: Error verifying grant '{grant_id_raw}': {exc}. Demoting to READ_ONLY.")
            else:
                logger.warning(f"SANDBOX SECURITY: No verified grant provided for task '{task.task_id}'. Demoting to READ_ONLY.")
        else:
            access_mode = SandboxAccessMode.READ_ONLY

        # PRISM: Resolve network profile and sanitize env vars
        req_profile_raw = task.metadata.get("network_profile")
        if not req_profile_raw and "network_enabled" in task.metadata and not task.metadata["network_enabled"]:
            req_profile = NetworkProfile.ISOLATED
        elif req_profile_raw:
            try:
                req_profile = NetworkProfile(req_profile_raw)
            except ValueError:
                req_profile = NetworkProfile.OPEN_BRIDGE
        else:
            req_profile = NetworkProfile.OPEN_BRIDGE

        access_req = NetworkAccessRequest(
            requested_profile=req_profile,
            custom_env=dict(task.metadata.get("env_vars", {})),
            reason=task.metadata.get("network_reason")
        )

        owner_override_raw = task.metadata.get("owner_network_override")
        owner_override = None
        if owner_override_raw:
            try:
                owner_override = NetworkProfile(owner_override_raw)
            except ValueError:
                pass

        decision = self.network_resolver.resolve(
            session_id=session_id,
            task_id=str(task.task_id),
            request=access_req,
            owner_override=owner_override,
        )

        return SandboxPolicy(
            session_id=session_id,
            workspace_dir=workspace_path,
            access_mode=access_mode,
            image_name=self.default_image,
            network_enabled=decision.network_enabled,
            network_mode=decision.effective_network_mode,
            env_vars=decision.effective_env_vars,
            network_profile=decision.authorized_profile.value,
            read_only_root=True,
            drop_all_caps=True,
            no_new_privileges=True,
            user="1000:1000",
        )

    async def launch(
        self,
        task: AgentTask,
        session_id: str,
        workspace_path: Path,
        command_args: Optional[List[str]] = None,
    ) -> SandboxProcessHandle:
        """
        Validates environment readiness and launches containerized agent session.
        Fail-Closed: NEVER falls back to host execution.
        """
        # 1. Enforce live readiness check
        report = self.checker.check_readiness(self.default_image)
        if report.state != SandboxState.READY:
            err_msg = (
                f"SECURITY REJECTION: Sandbox is not ready for execution (State: {report.state.value}). "
                f"Missing: {report.missing_capabilities}. Details: {report.details}"
            )
            logger.error(err_msg)
            raise PermissionError(err_msg)

        # 2. Derive policy
        policy = self.derive_policy(task, session_id, workspace_path)

        # 3. Launch isolated container via backend
        return await self.backend.launch(policy, command_args=command_args or ["acp"])
