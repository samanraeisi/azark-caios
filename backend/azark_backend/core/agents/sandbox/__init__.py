"""
AZARK OS — Agent Sandbox Package (AG-03).
Provides containerized execution isolation, process handling, and policy coordination.
Phase 4 adds the hardened execution guard (SandboxProfile, ResourceLimits,
NetworkEgressGrant, WorkspaceMountGuard, build_hardened_docker_args,
SandboxRuntimeGate) integrated with the Docker backend.
"""

from core.agents.sandbox.models import (
    SandboxAccessMode,
    SandboxPolicy,
    SandboxProcessHandle,
)
from core.agents.sandbox.docker_backend import (
    DockerSandboxBackend,
    DockerProcessHandle,
    SecurityError,
)
from core.agents.sandbox.hardening import (
    DEFAULT_GRANT_SECRET,
    LOCAL_READONLY_ALLOWED,
    NetworkEgressGrant,
    ResourceLimits,
    SandboxProfile,
    SandboxRuntimeGate,
    SandboxUnavailableError,
    SandboxPolicyError,
    WorkspaceMountGuard,
    build_hardened_docker_args,
    scrub_sandbox_env,
)
from core.agents.sandbox.launcher import SandboxProcessLauncher

__all__ = [
    "SandboxAccessMode",
    "SandboxPolicy",
    "SandboxProcessHandle",
    "DockerSandboxBackend",
    "DockerProcessHandle",
    "SecurityError",
    "SandboxProcessLauncher",
    # Phase 4 hardened execution guard
    "DEFAULT_GRANT_SECRET",
    "LOCAL_READONLY_ALLOWED",
    "NetworkEgressGrant",
    "ResourceLimits",
    "SandboxProfile",
    "SandboxRuntimeGate",
    "SandboxUnavailableError",
    "SandboxPolicyError",
    "WorkspaceMountGuard",
    "build_hardened_docker_args",
    "scrub_sandbox_env",
]
