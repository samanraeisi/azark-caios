"""
AZARK OS — Phase 4 Hardened Sandbox Policy & Execution Guard Tests.
100% offline; no Docker daemon required. Uses clean command-builder/runner seams.
Covers SandboxProfile, ResourceLimits, NetworkEgressGrant, WorkspaceMountGuard,
build_hardened_docker_args, scrub_sandbox_env, and SandboxRuntimeGate.
"""

from datetime import datetime, timezone
from pathlib import Path, PureWindowsPath
from unittest.mock import patch

import pytest

from core.agents.sandbox.hardening import (
    DEFAULT_GRANT_SECRET,
    LOCAL_READONLY_ALLOWED,
    NetworkEgressGrant,
    ResourceLimits,
    SandboxProfile,
    SandboxPolicyError,
    SandboxRuntimeGate,
    SandboxUnavailableError,
    WorkspaceMountGuard,
    build_hardened_docker_args,
    scrub_sandbox_env,
)

# --------------------------------------------------------------------------
# ResourceLimits: defaults + hard caps
# --------------------------------------------------------------------------


def test_resource_limits_defaults():
    limits = ResourceLimits()
    assert limits.memory_mb == 512
    assert limits.cpus == 1.0
    assert limits.pids_limit == 64
    assert limits.timeout_seconds == 30
    assert limits.tmpfs_mb == 64


def test_resource_limits_hard_caps_rejected():
    with pytest.raises(ValueError, match="memory_mb"):
        ResourceLimits(memory_mb=2049)
    with pytest.raises(ValueError, match="cpus"):
        ResourceLimits(cpus=2.1)
    with pytest.raises(ValueError, match="pids_limit"):
        ResourceLimits(pids_limit=257)
    with pytest.raises(ValueError, match="timeout_seconds"):
        ResourceLimits(timeout_seconds=121)
    with pytest.raises(ValueError, match="tmpfs_mb"):
        ResourceLimits(tmpfs_mb=1025)
    # Boundary values are accepted.
    assert ResourceLimits(memory_mb=2048, cpus=2.0, pids_limit=256, timeout_seconds=120).memory_mb == 2048


# --------------------------------------------------------------------------
# SandboxProfile
# --------------------------------------------------------------------------


def test_sandbox_profile_values():
    assert SandboxProfile.STRICT == "strict"
    assert SandboxProfile.WORKSPACE_RW == "workspace_rw"
    assert SandboxProfile.READONLY_AUDIT == "readonly_audit"


# --------------------------------------------------------------------------
# NetworkEgressGrant: valid / missing / expired fail-closed
# --------------------------------------------------------------------------


def _make_grant(expires_at=None, secret=DEFAULT_GRANT_SECRET):
    grant = NetworkEgressGrant(session_id="sess-1", task_id="task-1", expires_at=expires_at)
    grant.sign(secret)
    return grant


def test_network_without_grant_fails_closed():
    with pytest.raises(SandboxPolicyError, match="NetworkEgressGrant"):
        build_hardened_docker_args(image="img", network_mode="bridge")


def test_network_none_requires_no_grant():
    args = build_hardened_docker_args(image="img", network_mode="none")
    assert "--network=none" in args


def test_expired_grant_fails_closed():
    past = datetime(2020, 1, 1, tzinfo=timezone.utc)
    grant = _make_grant(expires_at=past)
    assert not grant.is_valid()
    with pytest.raises(SandboxPolicyError, match="NetworkEgressGrant"):
        build_hardened_docker_args(image="img", network_mode="bridge", network_grant=grant)


def test_valid_grant_allows_non_none_network():
    grant = _make_grant(expires_at=datetime(2030, 1, 1, tzinfo=timezone.utc))
    assert grant.is_valid()
    args = build_hardened_docker_args(image="img", network_mode="bridge", network_grant=grant)
    assert "--network=bridge" in args


def test_grant_tampered_secret_rejected():
    grant = _make_grant(secret="correct-secret")
    with pytest.raises(SandboxPolicyError, match="NetworkEgressGrant"):
        build_hardened_docker_args(
            image="img", network_mode="bridge", network_grant=grant, grant_secret="wrong-secret"
        )


# --------------------------------------------------------------------------
# build_hardened_docker_args: mandatory hardening flags
# --------------------------------------------------------------------------


def test_hardened_docker_args_mandatory_flags():
    args = build_hardened_docker_args(image="img", command_args=["acp"])
    cmd = " ".join(args)
    for flag in (
        "--cap-drop=ALL",
        "--security-opt=no-new-privileges:true",
        "--read-only",
        "--network=none",
        "--tmpfs /tmp:rw,noexec,nosuid,size=64m",
        "--memory",
        "--memory-swap",
        "--cpus",
        "--pids-limit",
        "--user",
        "AZARK_LLM_GATEWAY_POLICY=airllm_only",
    ):
        assert flag in cmd, f"missing flag: {flag}"
    assert "--user 1000:1000" in cmd
    assert "0:0" not in cmd
    user_token = cmd.split("--user ")[-1].split(" ")[0]
    assert user_token == "1000:1000"
    assert user_token != "0:0"


def test_hardened_docker_args_resource_limits_applied():
    args = build_hardened_docker_args(
        image="img",
        resource_limits=ResourceLimits(memory_mb=256, cpus=0.5, pids_limit=32, tmpfs_mb=32),
    )
    cmd = " ".join(args)
    assert "--memory=256m" in cmd or ("--memory" in cmd and "256m" in cmd)
    assert "--memory-swap=256m" in cmd or ("--memory-swap" in cmd and "256m" in cmd)
    assert "--cpus=0.5" in cmd or ("--cpus" in cmd and "0.5" in cmd)
    assert "--pids-limit=32" in cmd or ("--pids-limit" in cmd and "32" in cmd)
    assert "size=32m" in cmd


def test_hardened_docker_args_strips_secret_env_preserves_airllm_policy():
    args = build_hardened_docker_args(
        image="img",
        env_vars={
            "OPENAI_API_KEY": "sk-test",
            "GITHUB_TOKEN": "ghp_test",
            "AZARK_OWNER_SECRET": "topsecret",
            "SAFE_VAR": "hello",
        },
    )
    cmd = " ".join(args)
    assert "OPENAI_API_KEY" not in cmd
    assert "GITHUB_TOKEN" not in cmd
    assert "AZARK_OWNER_SECRET" not in cmd
    assert "SAFE_VAR=hello" in cmd
    assert "AZARK_LLM_GATEWAY_POLICY=airllm_only" in cmd


def test_hardened_docker_args_forces_airllm_policy_overrides_user_value():
    args = build_hardened_docker_args(image="img", env_vars={"AZARK_LLM_GATEWAY_POLICY": "other"})
    cmd = " ".join(args)
    assert "AZARK_LLM_GATEWAY_POLICY=airllm_only" in cmd
    assert "AZARK_LLM_GATEWAY_POLICY=other" not in cmd


def test_hardened_docker_args_rejects_root_user():
    for bad_user in ("0:0", "0", "root", "root:root"):
        with pytest.raises(SandboxPolicyError, match="Root user"):
            build_hardened_docker_args(image="img", user_uid_gid=bad_user)


# --------------------------------------------------------------------------
# scrub_sandbox_env
# --------------------------------------------------------------------------


def test_scrub_sandbox_env_strips_secrets():
    cleaned = scrub_sandbox_env(
        {
            "OPENAI_API_KEY": "sk-1",
            "GITHUB_TOKEN": "ghp-1",
            "AZARK_OWNER_SECRET": "s",
            "DB_PASSWORD": "p",
            "SESSION_COOKIE": "c",
            "AUTH_HEADER": "h",
            "SAFE_VAR": "v",
        }
    )
    for key in ("OPENAI_API_KEY", "GITHUB_TOKEN", "AZARK_OWNER_SECRET", "DB_PASSWORD", "SESSION_COOKIE", "AUTH_HEADER"):
        assert key not in cleaned
    assert cleaned["SAFE_VAR"] == "v"
    assert cleaned["AZARK_LLM_GATEWAY_POLICY"] == "airllm_only"


# --------------------------------------------------------------------------
# WorkspaceMountGuard
# --------------------------------------------------------------------------


def test_workspace_mount_guard_allows_inside_workspace(tmp_path: Path):
    (tmp_path / "sub").mkdir()
    target = tmp_path / "sub" / "file.txt"
    result = WorkspaceMountGuard(tmp_path).validate(target)
    assert isinstance(result, Path)
    assert result.is_relative_to(tmp_path.resolve())


def test_workspace_mount_guard_blocks_traversal(tmp_path: Path):
    guard = WorkspaceMountGuard(tmp_path)
    with pytest.raises(SandboxPolicyError, match="traversal"):
        guard.validate(str(tmp_path / ".." / "outside"))


def test_workspace_mount_guard_blocks_docker_socket(tmp_path: Path):
    guard = WorkspaceMountGuard(tmp_path)
    with pytest.raises(SandboxPolicyError):
        guard.validate("/var/run/docker.sock")


def test_workspace_mount_guard_blocks_ssh_dotenv(tmp_path: Path):
    guard = WorkspaceMountGuard(tmp_path)
    (tmp_path / ".ssh").mkdir()
    (tmp_path / ".env").write_text("x=1", encoding="utf-8")
    with pytest.raises(SandboxPolicyError):
        guard.validate(str(tmp_path / ".ssh"))
    with pytest.raises(SandboxPolicyError):
        guard.validate(str(tmp_path / ".env"))


def test_workspace_mount_guard_blocks_windows_system32(tmp_path: Path):
    guard = WorkspaceMountGuard(tmp_path)
    with pytest.raises(SandboxPolicyError):
        guard.validate("C:\\Windows\\System32")
    with pytest.raises(SandboxPolicyError):
        guard.validate("\\Windows\\System32")


# --------------------------------------------------------------------------
# Cross-platform sensitive-path classification (Windows regression, P0):
# sensitive components must be rejected on POSIX AND Windows style paths,
# with either separator and any casing; safe env templates stay allowed.
# --------------------------------------------------------------------------

_WINDOWS_SENSITIVE_PATHS = (
    "C:\\workspace\\.env",
    "C:\\workspace\\.env.local",
    "C:\\workspace\\.env.production",
    "c:\\users\\dev\\.ssh\\id_rsa",
    "C:\\Users\\dev\\.ssh\\id_ed25519",
    "C:\\workspace\\.aws\\credentials",
    "C:\\workspace\\.gnupg\\private-keys-v1.d\\k",
    "c:\\workspace\\.ENV",
    "C:/workspace/.ssh/id_ed25519",
    "C:/workspace/.env.local",
    "\\\\server\\share\\.env",
    "workspace\\sub\\.env",
    ".env.production",
    "repo\\.git\\config",
    "repo\\.git\\hooks\\pre-commit",
    "C:\\workspace\\.kube\\config",
    "C:\\workspace\\id_rsa",
    "C:\\workspace\\server.key",
    "C:\\workspace\\cert.pem",
    "C:\\Windows\\System32",
)


@pytest.mark.parametrize("raw", _WINDOWS_SENSITIVE_PATHS)
def test_workspace_mount_guard_blocks_windows_sensitive_paths(tmp_path: Path, raw: str):
    guard = WorkspaceMountGuard(tmp_path)
    with pytest.raises(SandboxPolicyError, match="sensitive"):
        guard.validate(raw)


@pytest.mark.parametrize("raw", _WINDOWS_SENSITIVE_PATHS)
def test_is_sensitive_true_for_pure_windows_paths(tmp_path: Path, raw: str):
    # Direct classification check via PureWindowsPath parts (host-independent).
    guard = WorkspaceMountGuard(tmp_path)
    parsed = PureWindowsPath(raw)
    assert guard._is_sensitive(str(parsed), list(parsed.parts), True) is True


@pytest.mark.parametrize(
    "rel",
    (".aws", ".env.local", ".gnupg", ".kube", "id_rsa", "key.pem", "id_ed25519"),
)
def test_workspace_mount_guard_blocks_posix_sensitive_components(tmp_path: Path, rel: str):
    guard = WorkspaceMountGuard(tmp_path)
    with pytest.raises(SandboxPolicyError, match="sensitive"):
        guard.validate(str(tmp_path / rel))


def test_workspace_mount_guard_blocks_git_config_and_hooks(tmp_path: Path):
    guard = WorkspaceMountGuard(tmp_path)
    for rel in (".git/config", ".git/hooks/pre-commit"):
        with pytest.raises(SandboxPolicyError, match="sensitive"):
            guard.validate(str(tmp_path / rel))


@pytest.mark.parametrize("safe_name", (".env.example", ".env.sample"))
def test_workspace_mount_guard_allows_safe_env_templates(tmp_path: Path, safe_name: str):
    guard = WorkspaceMountGuard(tmp_path)
    target = tmp_path / safe_name
    target.write_text("EXAMPLE=1\n", encoding="utf-8")
    parsed = PureWindowsPath(safe_name)
    assert guard._is_sensitive(str(parsed), list(parsed.parts), True) is False
    result = guard.validate(str(target))
    assert result.is_relative_to(tmp_path.resolve())


def test_workspace_mount_guard_blocks_symlink_to_sensitive_inside_workspace(tmp_path: Path):
    guard = WorkspaceMountGuard(tmp_path)
    (tmp_path / ".env").write_text("SECRET=1\n", encoding="utf-8")
    (tmp_path / ".ssh").mkdir()
    (tmp_path / ".env.example").write_text("EXAMPLE=1\n", encoding="utf-8")
    innocent_env_link = tmp_path / "notes.txt"
    innocent_ssh_link = tmp_path / "docs_link"
    safe_link = tmp_path / "readme_link.txt"
    try:
        innocent_env_link.symlink_to(tmp_path / ".env")
        innocent_ssh_link.symlink_to(tmp_path / ".ssh")
        safe_link.symlink_to(tmp_path / ".env.example")
    except OSError:
        pytest.skip("symlinks unavailable on this platform")

    with pytest.raises(SandboxPolicyError, match="sensitive"):
        guard.validate(str(innocent_env_link))
    with pytest.raises(SandboxPolicyError, match="sensitive"):
        guard.validate(str(innocent_ssh_link))
    # A symlink to a safe template inside the workspace remains allowed.
    result = guard.validate(str(safe_link))
    assert result.name == ".env.example"


def test_workspace_mount_guard_blocks_real_symlink_escape(tmp_path: Path):
    guard = WorkspaceMountGuard(tmp_path)
    link = tmp_path / "escape_link"
    try:
        link.symlink_to("/tmp")
    except OSError:
        pytest.skip("symlinks unavailable on this platform")
    with pytest.raises(SandboxPolicyError, match="escapes|sensitive|traversal"):
        guard.validate(str(link))


# --------------------------------------------------------------------------
# SandboxRuntimeGate: fail-closed + LOCAL_READONLY_ALLOWED exception
# --------------------------------------------------------------------------


def test_missing_docker_runtime_fails_closed_no_host_fallback():
    calls = []

    def _fake_subprocess(*a, **k):
        calls.append(("subprocess", a))
        raise AssertionError("host subprocess fallback must not be used")

    with patch("core.agents.sandbox.hardening.shutil.which", return_value=None), \
            patch("subprocess.run", side_effect=_fake_subprocess), \
            patch("asyncio.create_subprocess_exec", side_effect=_fake_subprocess):
        gate = SandboxRuntimeGate()
        assert gate.is_available() is False
        with pytest.raises(SandboxUnavailableError, match="fail-closed"):
            gate.enforce(requires_container=True)
        assert calls == [], "host subprocess must never be invoked under fail-closed"


def test_local_readonly_allowed_exception_requires_allowlist_and_no_shell():
    with patch("core.agents.sandbox.hardening.shutil.which", return_value=None):
        gate = SandboxRuntimeGate()
        # shell=True rejected
        with pytest.raises(SandboxPolicyError, match="shell=False"):
            gate.enforce(low_risk_mode=True, command=["ls"], allowlist={"ls"}, shell=True)
        # empty command rejected
        with pytest.raises(SandboxPolicyError, match="non-empty command list"):
            gate.enforce(low_risk_mode=True, command=[], allowlist={"ls"}, shell=False)
        # not in allowlist rejected
        with pytest.raises(SandboxPolicyError, match="allowlist"):
            gate.enforce(low_risk_mode=True, command=["rm"], allowlist={"ls"}, shell=False)
        # valid allowlist + shell=False allowed without docker
        gate.enforce(low_risk_mode=True, command=["ls", "cat"], allowlist={"ls", "cat"}, shell=False)


def test_local_readonly_allowed_constant():
    assert LOCAL_READONLY_ALLOWED == "local_readonly_allowed"
