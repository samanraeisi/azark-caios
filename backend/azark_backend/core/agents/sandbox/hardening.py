"""
AZARK OS — Hardened Sandbox Policy & Execution Guard (Phase 4).
Defines SandboxProfile, ResourceLimits, NetworkEgressGrant, WorkspaceMountGuard,
deterministic hardened Docker argument construction, and the fail-closed
SandboxRuntimeGate. Zero host-subprocess fallback for high-risk tool execution.
Cross-platform (POSIX + Windows 11). 100% offline; no Docker daemon required.
"""

from __future__ import annotations

import hashlib
import hmac
import shutil
from datetime import datetime, timedelta, timezone
from enum import Enum
from pathlib import Path, PurePosixPath, PureWindowsPath
from typing import Any, Callable, Collection, Dict, List, Optional, Sequence, Set, Tuple
from uuid import UUID, uuid4

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator


class SandboxPolicyError(Exception):
    """Raised when a hardened sandbox policy is violated (fail-closed)."""


class SandboxUnavailableError(Exception):
    """Raised when the container runtime is unavailable and host fallback is forbidden."""


class SandboxProfile(str, Enum):
    STRICT = "strict"
    WORKSPACE_RW = "workspace_rw"
    READONLY_AUDIT = "readonly_audit"


# Low-risk escape hatch: explicit local read-only execution without a container.
LOCAL_READONLY_ALLOWED = "local_readonly_allowed"

DEFAULT_GRANT_SECRET = "azark-sandbox-network-grant-v1"
DEFAULT_GATEWAY_POLICY = "airllm_only"
DEFAULT_NETWORK_MODE = "none"
DEFAULT_SANDBOX_USER = "1000:1000"

_SECRET_ENV_SUBSTRINGS = ("TOKEN", "KEY", "SECRET", "PASSWORD", "COOKIE", "AUTH")

_SENSITIVE_POSIX_PREFIXES = ("/etc/", "/proc/", "/sys/", "/var/run/docker.sock")
_SENSITIVE_POSIX_EXACT = ("/etc", "/proc", "/sys", "/var/run/docker.sock")
_SENSITIVE_POSIX_COMPONENTS = (".ssh", ".gnupg", ".env")

_SENSITIVE_WINDOWS_PREFIXES = (
    "C:\\Windows\\System32",
    "C:\\Windows",
    "\\Windows\\System32",
    "\\Windows",
)
_SENSITIVE_WINDOWS_COMPONENTS = ("system32", "windows")
_DOCKER_SOCKET_WINDOWS = "\\\\.\\pipe\\docker_engine"

# Cross-platform sensitive components: evaluated on BOTH POSIX and Windows
# style paths (either separator, case-insensitive) so a secret-bearing
# location can never slip through by changing separator style or host OS.
_SENSITIVE_COMPONENTS_ALWAYS = (".ssh", ".gnupg", ".aws", ".kube", ".git")
_SAFE_ENV_TEMPLATES = frozenset({".env.example", ".env.sample"})
_PRIVATE_KEY_COMPONENTS = frozenset({"id_rsa", "id_ed25519", "id_ecdsa", "id_dsa"})
_PRIVATE_KEY_SUFFIXES = (".pem", ".key", ".p12", ".pfx")


class ResourceLimits(BaseModel):
    """Container resource limits with enforced hard caps (fail-closed on violation)."""

    model_config = ConfigDict()

    memory_mb: int = 512
    cpus: float = 1.0
    pids_limit: int = 64
    timeout_seconds: int = 30
    tmpfs_mb: int = 64

    @field_validator("memory_mb")
    @classmethod
    def _cap_memory(cls, v: int) -> int:
        if v < 1 or v > 2048:
            raise ValueError(f"memory_mb must be within [1, 2048]; got {v}")
        return v

    @field_validator("cpus")
    @classmethod
    def _cap_cpus(cls, v: float) -> float:
        if v <= 0 or v > 2.0:
            raise ValueError(f"cpus must be within (0, 2.0]; got {v}")
        return v

    @field_validator("pids_limit")
    @classmethod
    def _cap_pids(cls, v: int) -> int:
        if v < 1 or v > 256:
            raise ValueError(f"pids_limit must be within [1, 256]; got {v}")
        return v

    @field_validator("timeout_seconds")
    @classmethod
    def _cap_timeout(cls, v: int) -> int:
        if v < 1 or v > 120:
            raise ValueError(f"timeout_seconds must be within [1, 120]; got {v}")
        return v

    @field_validator("tmpfs_mb")
    @classmethod
    def _cap_tmpfs(cls, v: int) -> int:
        if v < 1 or v > 1024:
            raise ValueError(f"tmpfs_mb must be within [1, 1024]; got {v}")
        return v


class NetworkEgressGrant(BaseModel):
    """Signed, scoped, time-bound network egress grant for a sandbox session."""

    model_config = ConfigDict()

    grant_id: UUID = Field(default_factory=uuid4)
    session_id: str
    task_id: str
    allowed_destinations: List[str] = Field(default_factory=list)
    issued_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))
    expires_at: Optional[datetime] = None
    scope: str = "sandbox_network"
    signature: Optional[str] = None

    @model_validator(mode="after")
    def _default_expiry(self) -> "NetworkEgressGrant":
        if self.expires_at is None:
            self.expires_at = self.issued_at + timedelta(hours=1)
        return self

    def _payload(self, secret_key: str) -> str:
        destinations = ",".join(sorted(self.allowed_destinations))
        return (
            f"{self.grant_id}|{self.session_id}|{self.task_id}|"
            f"{self.issued_at.isoformat()}|{self.expires_at.isoformat()}|"
            f"{self.scope}|{destinations}|{secret_key}"
        )

    def sign(self, secret_key: str = DEFAULT_GRANT_SECRET) -> str:
        mac = hmac.new(
            secret_key.encode("utf-8"),
            self._payload(secret_key).encode("utf-8"),
            hashlib.sha256,
        )
        self.signature = mac.hexdigest()
        return self.signature

    def is_valid(self, secret_key: str = DEFAULT_GRANT_SECRET) -> bool:
        if self.expires_at is None:
            return False
        now = datetime.now(timezone.utc)
        expires = self.expires_at
        if expires.tzinfo is None:
            expires = expires.replace(tzinfo=timezone.utc)
        if now >= expires:
            return False
        if not self.signature:
            return False
        expected = hmac.new(
            secret_key.encode("utf-8"),
            self._payload(secret_key).encode("utf-8"),
            hashlib.sha256,
        ).hexdigest()
        return hmac.compare_digest(self.signature or "", expected)


def _is_secret_env_key(key: str) -> bool:
    upper = str(key).upper()
    return any(sub in upper for sub in _SECRET_ENV_SUBSTRINGS)


def scrub_sandbox_env(env_vars: Optional[Dict[str, str]]) -> Dict[str, str]:
    """Strip secret-bearing env vars; force AZARK_LLM_GATEWAY_POLICY=airllm_only."""
    cleaned: Dict[str, str] = {}
    for k, v in (env_vars or {}).items():
        if _is_secret_env_key(k):
            continue
        cleaned[str(k)] = str(v)
    # Pin AirLLM-only gateway policy inside every launched container.
    cleaned["AZARK_LLM_GATEWAY_POLICY"] = DEFAULT_GATEWAY_POLICY
    return cleaned


def _validate_non_root_user(user: str) -> str:
    raw = str(user).strip()
    parts = raw.split(":")
    uid = parts[0]
    gid = parts[1] if len(parts) > 1 else uid
    if uid.lower() == "root" or uid == "0" or gid.lower() == "root" or gid == "0":
        raise SandboxPolicyError(f"Root user (0:0) is forbidden; got '{raw}'")
    return raw


class WorkspaceMountGuard:
    """Validates host mount paths against an explicit allowed workspace root."""

    def __init__(self, allowed_workspace_root: Any) -> None:
        self.allowed_workspace_root = Path(str(allowed_workspace_root))

    @staticmethod
    def _is_windows_path(raw: str) -> bool:
        return bool(PureWindowsPath(raw).drive) or "\\" in raw

    @staticmethod
    def _parse(raw: str):
        if WorkspaceMountGuard._is_windows_path(raw):
            return PureWindowsPath(raw), True
        return PurePosixPath(raw), False

    @staticmethod
    def _reject(reason: str) -> None:
        raise SandboxPolicyError(f"Workspace mount guard rejected path: {reason}")

    @staticmethod
    def _has_traversal(parts: Sequence[str]) -> bool:
        return any(p == ".." for p in parts)

    @staticmethod
    def _normalized_components(raw: str, parts: Sequence[str]) -> List[str]:
        """Lowercased components splitting on BOTH ``/`` and ``\\\\`` separators."""
        split_raw = [c.lower() for c in str(raw).replace("\\", "/").split("/")]
        parsed = [str(p).lower().replace("\\", "/") for p in parts]
        merged: List[str] = []
        for chunk in split_raw + parsed:
            for piece in chunk.split("/"):
                if piece and piece != ".":
                    merged.append(piece)
        return merged

    def _is_sensitive(self, raw: str, parts: Sequence[str], is_windows: bool) -> bool:
        raw_text = str(raw)
        lower = raw_text.lower()
        normalized = raw_text.replace("\\", "/")
        norm_lower = normalized.lower()
        if is_windows:
            for prefix in _SENSITIVE_WINDOWS_PREFIXES:
                if lower.startswith(prefix.lower()):
                    return True
                if norm_lower.startswith(prefix.lower().replace("\\", "/")):
                    return True
            if _DOCKER_SOCKET_WINDOWS.lower() in lower or "//./pipe/docker_engine" in norm_lower:
                return True
        for prefix in _SENSITIVE_POSIX_PREFIXES:
            if norm_lower.startswith(prefix):
                return True
        if norm_lower.rstrip("/") in _SENSITIVE_POSIX_EXACT or lower in _SENSITIVE_POSIX_EXACT:
            return True
        if "/var/run/docker.sock" in norm_lower:
            return True

        comps = self._normalized_components(raw_text, parts)
        comp_set = set(comps)
        if comp_set & set(_SENSITIVE_COMPONENTS_ALWAYS):
            return True
        if comp_set & set(_SENSITIVE_POSIX_COMPONENTS):
            return True
        for comp in comps:
            if comp == ".env":
                return True
            if comp.startswith(".env.") and comp not in _SAFE_ENV_TEMPLATES:
                return True
            if comp in _PRIVATE_KEY_COMPONENTS:
                return True
            if comp.endswith(_PRIVATE_KEY_SUFFIXES) and not comp.endswith(".pub"):
                return True
        for index in range(len(comps) - 1):
            if comps[index] == ".git" and comps[index + 1] in {"config", "hooks"}:
                return True
        if is_windows and comp_set & set(_SENSITIVE_WINDOWS_COMPONENTS):
            return True
        return False

    def validate(self, host_path: Any) -> Path:
        raw = str(host_path)
        _, is_windows = self._parse(raw)
        parts = list(self._parse(raw)[0].parts)
        if self._has_traversal(parts):
            self._reject("path traversal ('..') detected")
        if self._is_sensitive(raw, parts, is_windows):
            self._reject("sensitive host path detected")

        allowed_root = self.allowed_workspace_root
        try:
            allowed_root = allowed_root.resolve(strict=False)
        except (OSError, RuntimeError):
            if not allowed_root.is_absolute():
                allowed_root = allowed_root.resolve()

        try:
            resolved_host = Path(raw).resolve(strict=False)
        except (OSError, RuntimeError):
            resolved_host = Path(raw)

        resolved_raw = str(resolved_host)
        resolved_parsed, resolved_is_windows = self._parse(resolved_raw)
        if self._is_sensitive(resolved_raw, list(resolved_parsed.parts), resolved_is_windows):
            self._reject("resolved path targets sensitive host path")

        try:
            if resolved_host.is_relative_to(allowed_root):
                return resolved_host
        except AttributeError:
            pass

        try:
            if is_windows:
                PureWindowsPath(str(resolved_host)).relative_to(str(allowed_root))
            else:
                PurePosixPath(str(resolved_host)).relative_to(str(allowed_root))
        except ValueError:
            self._reject("path escapes allowed workspace root")

        return resolved_host


def build_hardened_docker_args(
    *,
    docker_bin: Optional[str] = None,
    image: str,
    command_args: Optional[List[str]] = None,
    resource_limits: Optional[ResourceLimits] = None,
    sandbox_profile: SandboxProfile = SandboxProfile.STRICT,
    network_mode: str = DEFAULT_NETWORK_MODE,
    network_grant: Optional[NetworkEgressGrant] = None,
    grant_secret: str = DEFAULT_GRANT_SECRET,
    env_vars: Optional[Dict[str, str]] = None,
    workspace_mount: Optional[Tuple[str, str, str]] = None,
    user_uid_gid: str = DEFAULT_SANDBOX_USER,
    container_name: Optional[str] = None,
    labels: Optional[Dict[str, str]] = None,
    tmpfs_override_mb: Optional[int] = None,
) -> List[str]:
    """Build a deterministic, fully-hardened ``docker create`` argument list."""
    limits = resource_limits or ResourceLimits()
    bin_path = docker_bin or shutil.which("docker") or "docker"

    # Fail-closed network: non-none requires a valid, unexpired grant.
    effective_network = network_mode
    if effective_network != "none":
        if network_grant is None or not network_grant.is_valid(secret_key=grant_secret):
            raise SandboxPolicyError(
                f"Network mode '{effective_network}' requires a valid, unexpired "
                "NetworkEgressGrant; fail-closed."
            )

    _validate_non_root_user(user_uid_gid)

    tmpfs_mb = tmpfs_override_mb if tmpfs_override_mb is not None else limits.tmpfs_mb

    args: List[str] = [bin_path, "create"]
    if container_name:
        args.extend(["--name", container_name])

    args.extend(
        [
            "--user",
            user_uid_gid,
            "--cap-drop=ALL",
            "--security-opt=no-new-privileges:true",
            "--read-only",
            "--tmpfs",
            f"/tmp:rw,noexec,nosuid,size={tmpfs_mb}m",
            f"--network={effective_network}",
            "--memory",
            f"{limits.memory_mb}m",
            "--memory-swap",
            f"{limits.memory_mb}m",
            "--cpus",
            str(limits.cpus),
            "--pids-limit",
            str(limits.pids_limit),
        ]
    )

    safe_env = scrub_sandbox_env(env_vars)
    for env_k, env_v in safe_env.items():
        args.extend(["-e", f"{env_k}={env_v}"])

    if workspace_mount:
        host, container, mode = workspace_mount
        args.extend(["-v", f"{host}:{container}:{mode}"])

    for k, v in (labels or {}).items():
        args.extend(["--label", f"{k}={v}"])

    args.append(image)
    if command_args:
        args.extend(command_args)

    return args


class SandboxRuntimeGate:
    """Fail-closed availability guard for container runtime execution."""

    def __init__(self, docker_bin: Optional[str] = None) -> None:
        self._explicit_docker_bin = docker_bin
        self.docker_bin = docker_bin or shutil.which("docker")

    def is_available(self) -> bool:
        if self._explicit_docker_bin:
            return shutil.which(self._explicit_docker_bin) is not None
        return shutil.which("docker") is not None

    def enforce(
        self,
        *,
        requires_container: bool = True,
        low_risk_mode: bool = False,
        command: Optional[List[str]] = None,
        allowlist: Optional[Collection[str]] = None,
        shell: bool = True,
    ) -> None:
        if low_risk_mode:
            # LOCAL_READONLY_ALLOWED exception: strict allowlist + no shell.
            if shell is not False:
                raise SandboxPolicyError("LOCAL_READONLY_ALLOWED requires shell=False")
            if not command:
                raise SandboxPolicyError("LOCAL_READONLY_ALLOWED requires a non-empty command list")
            allowed: Set[str] = set(allowlist or [])
            if not set(command).issubset(allowed):
                raise SandboxPolicyError("Command not in strict LOCAL_READONLY_ALLOWED allowlist")
            return
        if requires_container and not self.is_available():
            raise SandboxUnavailableError(
                "Container runtime (docker) is unavailable; fail-closed: "
                "refusing host subprocess fallback."
            )


def get_hardened_sandbox_status(
    *,
    docker_available_check: Optional[Callable[[], bool]] = None,
    docker_bin: Optional[str] = None,
) -> Dict[str, Any]:
    """Return canonical Phase 4 hardened sandbox defaults and runtime availability.

    Checks Docker presence safely via ``shutil.which`` (or an injected predicate)
    without invoking the Docker daemon or blocking when Docker is absent.
    """
    if docker_available_check is not None:
        try:
            docker_available = bool(docker_available_check())
        except Exception:
            docker_available = False
    else:
        target_bin = docker_bin if docker_bin is not None else "docker"
        docker_available = shutil.which(target_bin) is not None

    return {
        "fail_closed": True,
        "default_network_mode": DEFAULT_NETWORK_MODE,
        "cap_drop": "ALL",
        "read_only_root": True,
        "no_new_privileges": True,
        "gateway_policy": DEFAULT_GATEWAY_POLICY,
        "default_user": DEFAULT_SANDBOX_USER,
        "default_profile": SandboxProfile.STRICT.value,
        "docker_available": docker_available,
    }
