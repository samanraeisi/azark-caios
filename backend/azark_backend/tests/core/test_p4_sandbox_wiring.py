"""
AZARK OS — Phase 4 Hardened Sandbox Live Wiring Tests.
100% offline; no live Docker daemon required.
Verifies:
- get_hardened_sandbox_status() reports truthful active defaults & Docker presence.
- AutonomousNightlyController wires SandboxProfile, ResourceLimits,
  WorkspaceMountGuard, build_hardened_docker_args, and SandboxRuntimeGate.
- Hardened Docker flags (--cap-drop=ALL, --security-opt=no-new-privileges:true,
  --read-only, --network=none, non-root user, secret env scrubbing,
  AZARK_LLM_GATEWAY_POLICY=airllm_only) are enforced on the live execution path.
- Sensitive paths, traversals, and symlink escapes (including in-workspace
  symlinks to sensitive files) are blocked fail-closed.
- Ungranted / expired / tampered network access fails closed.
- Missing Docker runtime fails closed with SandboxUnavailableError and NEVER
  falls back to an unsandboxed host shell.
"""

from __future__ import annotations

import subprocess
from datetime import datetime, timezone
from pathlib import Path
from typing import List, Tuple
from unittest.mock import patch

import pytest

from core.agents.sandbox import (
    DEFAULT_GATEWAY_POLICY,
    DEFAULT_GRANT_SECRET,
    DEFAULT_NETWORK_MODE,
    DEFAULT_SANDBOX_USER,
    NetworkEgressGrant,
    ResourceLimits,
    SandboxPolicyError,
    SandboxProfile,
    SandboxUnavailableError,
    WorkspaceMountGuard,
    get_hardened_sandbox_status,
)
from core.agents.sandbox.hardening import (
    get_hardened_sandbox_status as hardening_get_status,
)
from core.operator.nightly_sandbox import AutonomousNightlyController


def _make_signed_grant(
    *,
    expires_at: datetime | None = None,
    secret: str = DEFAULT_GRANT_SECRET,
) -> NetworkEgressGrant:
    grant = NetworkEgressGrant(
        session_id="nightly-sess-1",
        task_id="nightly-task-1",
        allowed_destinations=["registry.local"],
        expires_at=expires_at,
    )
    grant.sign(secret)
    return grant


class _RecordingRunner:
    """Offline command runner recording every hardened docker CLI invocation."""

    def __init__(self, *, create_stdout: str = "cid-abc123def456\n", fail_start: bool = False):
        self.calls: List[Tuple[List[str], int]] = []
        self.create_stdout = create_stdout
        self.fail_start = fail_start

    def __call__(self, cmd: List[str], timeout: int) -> subprocess.CompletedProcess:
        self.calls.append((list(cmd), timeout))
        subcmd = cmd[1] if len(cmd) > 1 else ""
        if subcmd == "create":
            return subprocess.CompletedProcess(cmd, 0, stdout=self.create_stdout, stderr="")
        if subcmd == "start":
            if self.fail_start:
                raise RuntimeError("simulated start failure")
            return subprocess.CompletedProcess(cmd, 0, stdout="1 passed in 0.01s\n", stderr="")
        if subcmd == "rm":
            return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")
        return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")


# --------------------------------------------------------------------------
# 1. get_hardened_sandbox_status()
# --------------------------------------------------------------------------


def test_get_hardened_sandbox_status_reexported_and_defaults():
    assert get_hardened_sandbox_status is hardening_get_status
    with patch("core.agents.sandbox.hardening.shutil.which", return_value=None):
        status = get_hardened_sandbox_status()
    assert status["fail_closed"] is True
    assert status["default_network_mode"] == DEFAULT_NETWORK_MODE == "none"
    assert status["cap_drop"] == "ALL"
    assert status["read_only_root"] is True
    assert status["no_new_privileges"] is True
    assert status["gateway_policy"] == DEFAULT_GATEWAY_POLICY == "airllm_only"
    assert status["default_user"] == DEFAULT_SANDBOX_USER == "1000:1000"
    assert status["default_profile"] == SandboxProfile.STRICT.value
    assert status["docker_available"] is False


def test_get_hardened_sandbox_status_reports_docker_available_truthfully():
    with patch("core.agents.sandbox.hardening.shutil.which", return_value="/usr/bin/docker"):
        status = get_hardened_sandbox_status()
    assert status["docker_available"] is True

    assert get_hardened_sandbox_status(docker_available_check=lambda: True)["docker_available"] is True
    assert get_hardened_sandbox_status(docker_available_check=lambda: False)["docker_available"] is False

    def _boom() -> bool:
        raise RuntimeError("daemon check failed")

    # Never raises or hangs on failed check
    assert get_hardened_sandbox_status(docker_available_check=_boom)["docker_available"] is False


def test_controller_sandbox_status_includes_controller_config(tmp_path: Path):
    ctrl = AutonomousNightlyController(
        repo_root=tmp_path,
        sandbox_profile=SandboxProfile.READONLY_AUDIT,
        require_container_verification=True,
    )
    with patch("core.agents.sandbox.hardening.shutil.which", return_value=None):
        status = ctrl.sandbox_status()
    assert status["fail_closed"] is True
    assert status["docker_available"] is False
    assert status["sandbox_profile"] == "readonly_audit"
    assert status["network_mode"] == "none"
    assert status["require_container_verification"] is True


# --------------------------------------------------------------------------
# 2. Hardened Docker flags & secret scrubbing on live nightly_sandbox path
# --------------------------------------------------------------------------


def test_nightly_controller_builds_hardened_docker_args(tmp_path: Path):
    limits = ResourceLimits(memory_mb=256, cpus=0.5, pids_limit=32, timeout_seconds=45, tmpfs_mb=32)
    ctrl = AutonomousNightlyController(
        repo_root=tmp_path,
        resource_limits=limits,
        docker_bin="/usr/bin/docker",
    )
    args = ctrl.prepare_hardened_docker_command(
        ["python3", "-m", "pytest", "-q"],
        env_vars={
            "OPENAI_API_KEY": "sk-secret",
            "GITHUB_TOKEN": "ghp-secret",
            "AZARK_OWNER_SECRET": "owner-secret",
            "DB_PASSWORD": "db-password",
            "AZARK_LLM_GATEWAY_POLICY": "unrestricted",
            "SAFE_FLAG": "enabled",
        },
    )
    joined = " ".join(args)
    for required in (
        "/usr/bin/docker create",
        "--user 1000:1000",
        "--cap-drop=ALL",
        "--security-opt=no-new-privileges:true",
        "--read-only",
        "--tmpfs /tmp:rw,noexec,nosuid,size=32m",
        "--network=none",
        "--memory 256m",
        "--memory-swap 256m",
        "--cpus 0.5",
        "--pids-limit 32",
        "AZARK_LLM_GATEWAY_POLICY=airllm_only",
        "SAFE_FLAG=enabled",
        f"-v {tmp_path.resolve()}:/workspace:ro",
    ):
        assert required in joined, f"missing hardened flag: {required!r} in {joined}"

    for secret in ("OPENAI_API_KEY", "GITHUB_TOKEN", "AZARK_OWNER_SECRET", "DB_PASSWORD", "unrestricted"):
        assert secret not in joined


def test_nightly_controller_profile_mount_mode_enforcement(tmp_path: Path):
    strict_ctrl = AutonomousNightlyController(repo_root=tmp_path, sandbox_profile=SandboxProfile.STRICT)
    with pytest.raises(SandboxPolicyError, match="forbidden"):
        strict_ctrl.prepare_hardened_docker_command(["python3", "-V"], mount_mode="rw")

    audit_ctrl = AutonomousNightlyController(repo_root=tmp_path, sandbox_profile=SandboxProfile.READONLY_AUDIT)
    with pytest.raises(SandboxPolicyError, match="forbidden"):
        audit_ctrl.prepare_hardened_docker_command(["python3", "-V"], mount_mode="rw")

    rw_ctrl = AutonomousNightlyController(repo_root=tmp_path, sandbox_profile=SandboxProfile.WORKSPACE_RW)
    args = rw_ctrl.prepare_hardened_docker_command(["python3", "-V"])
    assert f"{tmp_path.resolve()}:/workspace:rw" in args

    with pytest.raises(SandboxPolicyError, match="Unsupported"):
        rw_ctrl.prepare_hardened_docker_command(["python3", "-V"], mount_mode="rwz")


def test_nightly_controller_rejects_root_user_and_empty_command(tmp_path: Path):
    ctrl = AutonomousNightlyController(repo_root=tmp_path)
    with pytest.raises(SandboxPolicyError, match="non-empty"):
        ctrl.prepare_hardened_docker_command([])
    for bad_user in ("0:0", "0", "root", "root:root"):
        with pytest.raises(SandboxPolicyError, match="Root user"):
            ctrl.prepare_hardened_docker_command(["python3", "-V"], user_uid_gid=bad_user)


def test_run_in_hardened_sandbox_executes_create_start_rm_lifecycle(tmp_path: Path):
    runner = _RecordingRunner()
    ctrl = AutonomousNightlyController(
        repo_root=tmp_path,
        docker_bin="/usr/bin/docker",
        container_runner=runner,
    )
    with patch("core.agents.sandbox.hardening.shutil.which", return_value="/usr/bin/docker"):
        res = ctrl.run_in_hardened_sandbox(["python3", "-m", "py_compile", "/workspace/app.py"])
    assert res.returncode == 0
    assert [call[0][1] for call in runner.calls] == ["create", "start", "rm"]
    create_cmd = runner.calls[0][0]
    assert "--cap-drop=ALL" in create_cmd
    assert "--security-opt=no-new-privileges:true" in create_cmd
    assert "--read-only" in create_cmd
    assert "--network=none" in create_cmd
    assert runner.calls[1][0] == ["/usr/bin/docker", "start", "-a", "cid-abc123def456"]
    assert runner.calls[2][0] == ["/usr/bin/docker", "rm", "-f", "cid-abc123def456"]


def test_run_in_hardened_sandbox_cleans_up_container_on_start_error(tmp_path: Path):
    runner = _RecordingRunner(fail_start=True)
    ctrl = AutonomousNightlyController(
        repo_root=tmp_path,
        docker_bin="/usr/bin/docker",
        container_runner=runner,
    )
    with patch("core.agents.sandbox.hardening.shutil.which", return_value="/usr/bin/docker"):
        with pytest.raises(RuntimeError, match="simulated start failure"):
            ctrl.run_in_hardened_sandbox(["python3", "-V"])
    assert [call[0][1] for call in runner.calls] == ["create", "start", "rm"]


def test_run_in_hardened_sandbox_rejects_empty_container_id(tmp_path: Path):
    runner = _RecordingRunner(create_stdout="   \n")
    ctrl = AutonomousNightlyController(
        repo_root=tmp_path,
        docker_bin="/usr/bin/docker",
        container_runner=runner,
    )
    with patch("core.agents.sandbox.hardening.shutil.which", return_value="/usr/bin/docker"):
        with pytest.raises(SandboxPolicyError, match="empty container id"):
            ctrl.run_in_hardened_sandbox(["python3", "-V"])


# --------------------------------------------------------------------------
# 3. Sensitive, traversal, and symlink mount blocking
# --------------------------------------------------------------------------


def test_nightly_controller_blocks_sensitive_and_traversal_mounts(tmp_path: Path):
    ctrl = AutonomousNightlyController(repo_root=tmp_path)
    (tmp_path / ".env").write_text("SECRET=1\n", encoding="utf-8")
    (tmp_path / ".ssh").mkdir()

    blocked_paths = [
        str(tmp_path / ".." / "outside"),
        "/var/run/docker.sock",
        "/etc/passwd",
        "/etc",
        "/proc",
        "/sys",
        str(tmp_path / ".env"),
        str(tmp_path / ".ssh"),
        "C:\\Windows\\System32",
        "\\Windows\\System32",
        "\\\\.\\pipe\\docker_engine",
    ]
    for bad in blocked_paths:
        with pytest.raises(SandboxPolicyError):
            ctrl.prepare_hardened_docker_command(["python3", "-V"], mount_path=bad)


def test_nightly_controller_blocks_symlink_escape_and_symlink_to_dotenv(tmp_path: Path):
    ctrl = AutonomousNightlyController(repo_root=tmp_path)
    outside = tmp_path.parent / f"outside_{tmp_path.name}"
    outside.mkdir(exist_ok=True)
    escape_link = tmp_path / "escape_dir"
    dotenv = tmp_path / ".env"
    dotenv.write_text("KEY=value\n", encoding="utf-8")
    dotenv_link = tmp_path / "innocent_name.txt"
    try:
        escape_link.symlink_to(outside)
        dotenv_link.symlink_to(dotenv)
    except OSError:
        pytest.skip("Symlink creation requires elevated privileges on this platform.")

    with pytest.raises(SandboxPolicyError):
        ctrl.prepare_hardened_docker_command(["python3", "-V"], mount_path=escape_link)
    with pytest.raises(SandboxPolicyError):
        ctrl.prepare_hardened_docker_command(["python3", "-V"], mount_path=dotenv_link)
    with pytest.raises(SandboxPolicyError):
        WorkspaceMountGuard(tmp_path).validate(dotenv_link)


_WINDOWS_SENSITIVE_MOUNTS = (
    "C:\\workspace\\.env",
    "C:\\workspace\\.env.local",
    "C:\\Users\\dev\\.ssh\\id_rsa",
    "C:\\workspace\\.aws\\credentials",
    "C:/workspace/.gnupg/private-keys-v1.d\\k",
    "c:\\workspace\\.ENV",
    "repo\\.git\\config",
    "C:\\workspace\\id_ed25519",
    "C:\\workspace\\server.key",
)


@pytest.mark.parametrize("bad_mount", _WINDOWS_SENSITIVE_MOUNTS)
def test_nightly_controller_blocks_windows_sensitive_mounts(tmp_path: Path, bad_mount: str):
    # Docker mount construction must never be reached for sensitive mounts.
    runner = _RecordingRunner()
    ctrl = AutonomousNightlyController(repo_root=tmp_path, container_runner=runner)
    with pytest.raises(SandboxPolicyError, match="sensitive"):
        ctrl.prepare_hardened_docker_command(["python3", "-V"], mount_path=bad_mount)
    assert runner.calls == []


@pytest.mark.parametrize(
    "bad_changed",
    ("..\\outside.py", "sub\\.env", ".env.local", "core\\..\\.ssh\\id_rsa"),
)
def test_verification_gate_blocks_windows_style_paths(tmp_path: Path, bad_changed: str):
    ctrl = AutonomousNightlyController(repo_root=tmp_path)
    with pytest.raises(SandboxPolicyError):
        ctrl.run_verification_gate([bad_changed], [])


def test_nightly_controller_blocks_symlink_to_ssh_dir(tmp_path: Path):
    ctrl = AutonomousNightlyController(repo_root=tmp_path)
    ssh_dir = tmp_path / ".ssh"
    ssh_dir.mkdir()
    link = tmp_path / "innocent_dir"
    try:
        link.symlink_to(ssh_dir)
    except OSError:
        pytest.skip("Symlink creation requires elevated privileges on this platform.")
    with pytest.raises(SandboxPolicyError, match="sensitive"):
        ctrl.prepare_hardened_docker_command(["python3", "-V"], mount_path=link)
    with pytest.raises(SandboxPolicyError, match="sensitive"):
        WorkspaceMountGuard(tmp_path).validate(link)


def test_verification_gate_blocks_traversal_dotenv_and_symlink(tmp_path: Path):
    ctrl = AutonomousNightlyController(repo_root=tmp_path)
    with pytest.raises(SandboxPolicyError):
        ctrl.run_verification_gate(["../outside.py"], [])
    with pytest.raises(SandboxPolicyError):
        ctrl.run_verification_gate([".env"], [])
    with pytest.raises(SandboxPolicyError):
        ctrl.run_verification_gate([], ["../outside_test.py::test_evil"])
    with pytest.raises(SandboxPolicyError):
        ctrl.run_verification_gate([], [".env::test_secret"])


# --------------------------------------------------------------------------
# 4. Network isolation enforcement
# --------------------------------------------------------------------------


def test_nightly_controller_blocks_ungranted_expired_and_tampered_network(tmp_path: Path):
    ctrl = AutonomousNightlyController(repo_root=tmp_path)

    with pytest.raises(SandboxPolicyError, match="NetworkEgressGrant"):
        ctrl.prepare_hardened_docker_command(["python3", "-V"], network_mode="bridge")

    expired = _make_signed_grant(expires_at=datetime(2020, 1, 1, tzinfo=timezone.utc))
    with pytest.raises(SandboxPolicyError, match="NetworkEgressGrant"):
        ctrl.prepare_hardened_docker_command(
            ["python3", "-V"],
            network_mode="bridge",
            network_grant=expired,
        )

    wrong_secret = _make_signed_grant(
        expires_at=datetime(2030, 1, 1, tzinfo=timezone.utc),
        secret="other-secret",
    )
    with pytest.raises(SandboxPolicyError, match="NetworkEgressGrant"):
        ctrl.prepare_hardened_docker_command(
            ["python3", "-V"],
            network_mode="bridge",
            network_grant=wrong_secret,
            grant_secret=DEFAULT_GRANT_SECRET,
        )

    valid = _make_signed_grant(expires_at=datetime(2030, 1, 1, tzinfo=timezone.utc))
    args = ctrl.prepare_hardened_docker_command(
        ["python3", "-V"],
        network_mode="bridge",
        network_grant=valid,
    )
    assert "--network=bridge" in args


# --------------------------------------------------------------------------
# 5. Fail-closed when Docker is unavailable (zero host shell fallback)
# --------------------------------------------------------------------------


def test_missing_docker_fails_closed_no_host_shell_fallback(tmp_path: Path):
    runner = _RecordingRunner()
    ctrl = AutonomousNightlyController(
        repo_root=tmp_path,
        container_runner=runner,
        require_container_verification=True,
    )

    def _forbid_subprocess(*args, **kwargs):
        raise AssertionError("Unsandboxed host subprocess fallback must never be called")

    with patch("core.agents.sandbox.hardening.shutil.which", return_value=None), \
            patch("subprocess.run", side_effect=_forbid_subprocess):
        with pytest.raises(SandboxUnavailableError, match="fail-closed"):
            ctrl.run_in_hardened_sandbox(["python3", "-V"])
        with pytest.raises(SandboxUnavailableError, match="fail-closed"):
            ctrl.run_verification_gate([], [])

    assert runner.calls == []


def test_container_verification_gate_runs_hardened_docker_commands(tmp_path: Path):
    mod = tmp_path / "mod.py"
    tst = tmp_path / "test_mod.py"
    mod.write_text("VALUE = 1\n", encoding="utf-8")
    tst.write_text("def test_ok():\n    assert True\n", encoding="utf-8")

    runner = _RecordingRunner()
    ctrl = AutonomousNightlyController(
        repo_root=tmp_path,
        docker_bin="/usr/bin/docker",
        container_runner=runner,
        require_container_verification=True,
    )

    with patch("core.agents.sandbox.hardening.shutil.which", return_value="/usr/bin/docker"):
        passed, output = ctrl.run_verification_gate(
            changed_files=["mod.py"],
            pytest_targets=["test_mod.py::test_ok"],
            env_vars={"OPENAI_API_KEY": "sk-must-be-scrubbed", "BUILD_TAG": "nightly"},
        )

    assert passed is True
    assert "[PASS] py_compile (1 file(s))" in output
    assert "[PASS] pytest:" in output

    create_calls = [cmd for cmd, _ in runner.calls if len(cmd) > 1 and cmd[1] == "create"]
    assert len(create_calls) == 2
    for cmd in create_calls:
        joined = " ".join(cmd)
        assert "--cap-drop=ALL" in joined
        assert "--security-opt=no-new-privileges:true" in joined
        assert "--read-only" in joined
        assert "--network=none" in joined
        assert "--user 1000:1000" in joined
        assert "AZARK_LLM_GATEWAY_POLICY=airllm_only" in joined
        assert "BUILD_TAG=nightly" in joined
        assert "OPENAI_API_KEY" not in joined

    assert "/workspace/mod.py" in create_calls[0]
    assert "/workspace/test_mod.py::test_ok" in create_calls[1]
    assert "cache_dir=/tmp/.pytest_cache" in " ".join(create_calls[1])
