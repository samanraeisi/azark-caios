"""
AZARK OS — Agent Sandbox Security Unit & Integration Test Suite (AG-03).
Covers readiness checks, policy validation, container isolation, fail-closed behavior,
and live Docker execution.
"""

import asyncio
import json
import os
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch
from uuid import uuid4

import pytest

from core.agents.adapters.opencode_acp_adapter import OpenCodeACPAdapter
from core.agents.runtime_contract import AgentExecutionMode, AgentTask
from core.agents.sandbox.docker_backend import (
    DockerProcessHandle,
    DockerSandboxBackend,
    SecurityError,
)
from core.agents.sandbox.launcher import SandboxProcessLauncher
from core.agents.sandbox.models import (
    SandboxAccessMode,
    SandboxPolicy,
)
from core.security.sandbox_readiness import (
    SandboxReadinessChecker,
    SandboxReadinessReport,
    SandboxState,
)


@pytest.fixture
def workspace_dir(tmp_path: Path) -> Path:
    ws = tmp_path / "azark_workspace"
    ws.mkdir(parents=True, exist_ok=True)
    return ws


@pytest.fixture
def sample_task(workspace_dir: Path) -> AgentTask:
    return AgentTask(
        task_id=uuid4(),
        trace_id="test-trace-sandbox",
        instruction="Inspect secure workspace",
        workspace_dir=str(workspace_dir),
        execution_mode=AgentExecutionMode.READ_ONLY_PLAN,
    )


# --------------------------------------------------------------------------
# 1. Readiness & Fail-Closed Checks
# --------------------------------------------------------------------------
def test_docker_unavailable_leads_to_unavailable_state():
    with patch("shutil.which", return_value=None):
        report = SandboxReadinessChecker.check_readiness()
        assert report.state == SandboxState.UNAVAILABLE
        assert "docker_cli_missing" in report.missing_capabilities


def test_daemon_unreachable_fails_closed():
    with patch("shutil.which", return_value="/usr/bin/docker"), \
         patch("subprocess.run") as mock_run:
        mock_run.return_value = MagicMock(returncode=1, stderr="Cannot connect to daemon")
        report = SandboxReadinessChecker.check_readiness()
        assert report.state == SandboxState.UNAVAILABLE
        assert "docker_daemon_unreachable" in report.missing_capabilities


def test_missing_image_denies_startup():
    with patch("shutil.which", return_value="/usr/bin/docker"), \
         patch("subprocess.run") as mock_run:
        mock_run.side_effect = [
            MagicMock(returncode=0, stdout='{"Version":"29.1.3"}'),
            MagicMock(returncode=0, stdout='["name=seccomp"]'),
            MagicMock(returncode=1, stderr="No such image"),
        ]
        report = SandboxReadinessChecker.check_readiness("missing-image:latest")
        assert report.state == SandboxState.CONFIGURED
        assert "sandbox_image_missing" in report.missing_capabilities

        with pytest.raises(PermissionError, match="SECURITY BLOCK"):
            SandboxReadinessChecker.assert_sandbox_ready_for_execution("missing-image:latest")


# --------------------------------------------------------------------------
# 2. Policy Derivation & Mount Isolation
# --------------------------------------------------------------------------
def test_read_only_plan_forces_ro_mount(workspace_dir: Path, sample_task: AgentTask):
    launcher = SandboxProcessLauncher()
    policy = launcher.derive_policy(sample_task, "sess-01", workspace_dir)
    assert policy.access_mode == SandboxAccessMode.READ_ONLY
    assert policy.network_enabled is True
    assert policy.read_only_root is True
    assert policy.drop_all_caps is True
    assert policy.user == "1000:1000"


def test_sandbox_write_without_trusted_context_demotes_to_ro(workspace_dir: Path):
    untrusted_write_task = AgentTask(
        trace_id="t-write",
        instruction="Modify code",
        workspace_dir=str(workspace_dir),
        execution_mode=AgentExecutionMode.SANDBOX_WRITE,
    )
    launcher = SandboxProcessLauncher()
    policy = launcher.derive_policy(untrusted_write_task, "sess-02", workspace_dir)
    assert policy.access_mode == SandboxAccessMode.READ_ONLY


def test_sandbox_write_with_auth_context_allows_rw(workspace_dir: Path):
    from core.security.execution_context import TrustedExecutionRegistry, generate_action_fingerprint
    registry = TrustedExecutionRegistry()
    task_id = uuid4()
    fp = generate_action_fingerprint(str(task_id), "act-01", "write_file", {"path": "main.py"})
    grant = registry.issue_grant(
        tool_name="write_file",
        task_id=str(task_id),
        action_id="act-01",
        fingerprint=fp
    )
    trusted_write_task = AgentTask(
        task_id=task_id,
        trace_id="t-write-trusted",
        instruction="Modify code with approval",
        workspace_dir=str(workspace_dir),
        execution_mode=AgentExecutionMode.SANDBOX_WRITE,
        metadata={"trusted_grant_id": str(grant.grant_id), "authorized_write": True},
    )
    launcher = SandboxProcessLauncher(security_registry=registry)
    policy = launcher.derive_policy(trusted_write_task, "sess-03", workspace_dir)
    assert policy.access_mode == SandboxAccessMode.READ_WRITE


def test_sandbox_write_with_arbitrary_metadata_demotes_to_ro(workspace_dir: Path):
    # AG-04 requirement: arbitrary grant ID without registry validation MUST demote to READ_ONLY
    forged_write_task = AgentTask(
        trace_id="t-write-forged",
        instruction="Modify code with arbitrary metadata",
        workspace_dir=str(workspace_dir),
        execution_mode=AgentExecutionMode.SANDBOX_WRITE,
        metadata={"trusted_grant_id": str(uuid4()), "authorized_write": True},
    )
    launcher = SandboxProcessLauncher()
    policy = launcher.derive_policy(forged_write_task, "sess-03-forged", workspace_dir)
    assert policy.access_mode == SandboxAccessMode.READ_ONLY


# --------------------------------------------------------------------------
# 3. Docker Backend & Runtime Inspection Verification
# --------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_backend_detects_root_user_security_breach(workspace_dir: Path):
    backend = DockerSandboxBackend()
    policy = SandboxPolicy(session_id="sec-1", workspace_dir=workspace_dir)

    mock_checker = MagicMock()
    mock_checker.check_readiness.return_value = SandboxReadinessReport(state=SandboxState.READY)
    backend.checker = mock_checker

    fake_inspect = [{
        "Config": {"User": "root"},  # Security violation!
        "HostConfig": {
            "ReadonlyRootfs": True,
            "NetworkMode": "none",
            "Privileged": False,
            "CapDrop": ["ALL"],
            "SecurityOpt": ["no-new-privileges:true"],
        },
        "Mounts": [{"Destination": "/workspace", "RW": False}],
    }]

    with patch("asyncio.create_subprocess_exec") as mock_exec:
        create_p = AsyncMock()
        create_p.communicate.return_value = (b"c123\n", b"")
        create_p.returncode = 0

        inspect_p = AsyncMock()
        inspect_p.communicate.return_value = (json.dumps(fake_inspect).encode("utf-8"), b"")
        inspect_p.returncode = 0

        rm_p = AsyncMock()
        rm_p.communicate.return_value = (b"", b"")

        mock_exec.side_effect = [create_p, inspect_p, rm_p]

        with pytest.raises(SecurityError, match="root or empty user"):
            await backend.launch(policy)


@pytest.mark.asyncio
async def test_backend_detects_network_breach(workspace_dir: Path):
    backend = DockerSandboxBackend()
    policy = SandboxPolicy(session_id="sec-2", workspace_dir=workspace_dir, network_enabled=False, network_mode="none")

    mock_checker = MagicMock()
    mock_checker.check_readiness.return_value = SandboxReadinessReport(state=SandboxState.READY)
    backend.checker = mock_checker

    fake_inspect = [{
        "Config": {"User": "1000:1000"},
        "HostConfig": {
            "ReadonlyRootfs": True,
            "NetworkMode": "bridge",  # Network breach!
            "Privileged": False,
            "CapDrop": ["ALL"],
            "SecurityOpt": ["no-new-privileges:true"],
        },
        "Mounts": [{"Destination": "/workspace", "RW": False}],
    }]

    with patch("asyncio.create_subprocess_exec") as mock_exec:
        create_p = AsyncMock()
        create_p.communicate.return_value = (b"c123\n", b"")
        create_p.returncode = 0

        inspect_p = AsyncMock()
        inspect_p.communicate.return_value = (json.dumps(fake_inspect).encode("utf-8"), b"")
        inspect_p.returncode = 0

        rm_p = AsyncMock()
        rm_p.communicate.return_value = (b"", b"")

        mock_exec.side_effect = [create_p, inspect_p, rm_p]

        with pytest.raises(SecurityError, match="Network isolation breached"):
            await backend.launch(policy)


# --------------------------------------------------------------------------
# 4. Adapter Integration & Production Fail-Closed Policy
# --------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_adapter_fails_closed_when_sandbox_unready(workspace_dir: Path, sample_task: AgentTask):
    mock_checker = MagicMock()
    mock_checker.check_readiness.return_value = SandboxReadinessReport(
        state=SandboxState.UNAVAILABLE,
        missing_capabilities=["docker_daemon_down"],
    )

    launcher = SandboxProcessLauncher(readiness_checker=mock_checker)
    adapter = OpenCodeACPAdapter(workspace_root=workspace_dir, sandbox_launcher=launcher)

    with pytest.raises(PermissionError, match="SECURITY REJECTION: Sandbox is not ready"):
        await adapter.start_session(sample_task)
